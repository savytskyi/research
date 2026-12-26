"""Deployment helpers: initialise the database directory and check a storage configuration.

    python -m backend.storage init --dir /path/to/databases  # once, on the mounted external volume
    python -m backend.storage check                                       # before/after deploys, from healthcheck.sh

``init`` writes the marker that a configured SR_STORAGE_DIR must carry (storage/engine.py never creates a configured
directory), refusing the internal system disk unless ``--allow-internal-disk``. ``check`` reports, without writing to
any database, every condition the storage layer needs: directory mounted and initialised, file locks enforced
between processes, copy-on-write clones (optional; reported, used only with SR_STORAGE_SNAPSHOTS=clone), locks and spill files on the internal SSD, memory budget, free space,
schema state per database, WAL sizes and leftover snapshot clones (it collects those of dead processes).
"""

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

from . import config as storage_config, migrations
from .engine import (
    CLONE_UNSUPPORTED,
    StorageError,
    clone_file,
    collect_orphan_snapshots,
)

INTERNAL_VOLUME = Path("/System/Volumes/Data")


def _device(path):
    p = Path(path)
    while not p.exists():
        p = p.parent
    return os.stat(p).st_dev


def internal_device():
    return _device(INTERNAL_VOLUME if INTERNAL_VOLUME.exists() else "/")


def filesystem(path):
    """(filesystem type, volume name): diskutil on macOS, /proc/mounts on Linux, else (None, None)."""
    if sys.platform.startswith("linux"):
        try:
            best = (None, None, "")
            target = os.path.realpath(path)
            for line in Path("/proc/mounts").read_text().splitlines():
                dev, mnt, fstype = line.split()[:3]
                if (target == mnt or target.startswith(mnt.rstrip("/") + "/")) and len(
                    mnt
                ) >= len(best[2]):
                    best = (fstype, dev, mnt)
            return best[0], best[1]
        except Exception:
            return None, None
    try:
        # diskutil needs a mount point or device, not a directory inside the volume: resolve it with df first.
        df = subprocess.run(
            ["/bin/df", "-P", str(path)], capture_output=True, text=True, timeout=20
        )
        target = (
            df.stdout.splitlines()[-1].split()[0]
            if df.returncode == 0 and df.stdout.strip()
            else str(path)
        )
        out = subprocess.run(
            ["/usr/sbin/diskutil", "info", "-plist", target],
            capture_output=True,
            timeout=20,
        )
        info = plistlib.loads(out.stdout)
        return info.get("FilesystemType"), info.get("VolumeName")
    except Exception:
        return None, None


def clone_supported(directory):
    """True/False by cloning a tiny file inside ``directory`` (which must exist), None if it cannot be tested."""
    probe = Path(directory) / f".clone-probe.{os.getpid()}"
    copy = Path(str(probe) + ".clone")
    try:
        probe.write_bytes(b"probe")
        clone_file(probe, copy)
        return True
    except OSError as exc:
        return False if exc.errno in CLONE_UNSUPPORTED else None
    finally:
        for p in (probe, copy):
            try:
                p.unlink()
            except FileNotFoundError:
                pass


def locks_work(directory):
    """True when an exclusive lock taken here is seen by another process (fcntl, as DuckDB uses, and flock)."""
    directory = Path(directory)
    probe = directory / f".lock-probe.{os.getpid()}"
    fd = os.open(probe, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code = (
            "import fcntl,os,sys\n"
            f"fd=os.open({str(probe)!r},os.O_RDWR)\n"
            "try:\n fcntl.lockf(fd,fcntl.LOCK_EX|fcntl.LOCK_NB); sys.exit(0)\n"
            "except OSError: sys.exit(7)\n"
        )
        r = subprocess.run([sys.executable, "-c", code], timeout=30)
        return r.returncode == 7
    finally:
        os.close(fd)
        probe.unlink(missing_ok=True)


def init_dir(directory, allow_internal=False):
    if not directory:
        raise SystemExit("init needs --dir")
    d = Path(directory).expanduser()
    if not d.parent.is_dir():
        raise SystemExit(
            f"{d.parent} does not exist: mount the external volume first (nothing was created)"
        )
    if _device(d.parent) == internal_device() and not allow_internal:
        raise SystemExit(
            f"{d} is on the internal system disk; the databases belong on the external volume "
            f"(pass --allow-internal-disk to accept)"
        )
    d.mkdir(exist_ok=True)
    marker = d / storage_config.MARKER
    fstype, volume = filesystem(d)
    if not locks_work(d):
        raise SystemExit(
            f"{d} ({fstype}): file locks are not enforced between processes on this filesystem; "
            f"refusing to initialise databases there"
        )
    info = {
        "path": str(d),
        "filesystem": fstype,
        "volume": volume,
        "clone_supported": clone_supported(d),
        "locks_work": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if marker.exists():
        info["existing_marker"] = json.loads(marker.read_text() or "{}")
    else:
        marker.write_text(json.dumps(info, indent=2))
    return info


def _file_bytes(path):
    try:
        return path.stat().st_size
    except OSError:
        return None


def _database_files(db):
    wal = Path(str(db.path) + (".wal" if db.engine == "duckdb" else "-wal"))
    size = _file_bytes(db.path)
    return dict(
        engine=db.engine,
        path=os.path.realpath(db.path),
        exists=size is not None,
        bytes=size,
        wal_bytes=_file_bytes(wal) or 0,
    )


def locations(st):
    """Filesystem metadata for Administration. No database connections, probes or directory creation."""
    from .backup import default_dir

    s = st.settings
    paths = {
        name: os.path.realpath(path)
        for name, path in (
            ("database_dir", s.storage_dir),
            ("archive_dir", s.archive_root),
            ("backup_dir", default_dir(st)),
            ("lock_dir", s.lock_dir),
            ("temp_dir", s.temp_dir),
        )
    }
    databases = {name: _database_files(db) for name, db in sorted(st.databases.items())}
    directories = {}
    for path in sorted(
        set(paths.values())
        | {str(Path(db["path"]).parent) for db in databases.values()}
    ):
        try:
            usage = shutil.disk_usage(path) if Path(path).is_dir() else None
        except OSError:
            usage = None
        directories[path] = dict(
            exists=usage is not None, free_bytes=usage.free if usage else None
        )
    return dict(paths=paths, directories=directories, databases=databases)


def check(st):
    s = st.settings
    problems, warnings = [], []
    report = {
        "settings": {
            "root": str(s.root),
            "production": s.production,
            "storage_dir": str(s.storage_dir),
            "managed_dirs": [str(d) for d in s.managed_dirs],
            "lock_dir": str(s.lock_dir),
            "temp_dir": str(s.temp_dir),
            "snapshot_mode": s.snapshot_mode,
            "fsync_mode": s.fsync_mode,
            "checkpoint_mb": s.checkpoint_bytes / 1e6,
            "handover_checkpoint_mb": s.handover_checkpoint_bytes / 1e6,
            "memory_budget_mib": s.memory_budget // 2**20,
            "light_slots": s.light_slots,
            "heavy_slots": s.heavy_slots,
            "threads": s.threads,
        }
    }
    internal = internal_device()
    available = True
    for d in s.managed_dirs:
        if not (Path(d) / storage_config.MARKER).is_file():
            available = False
            problems.append(
                f"{d}: not mounted or not initialised (no {storage_config.MARKER}); run "
                f"python -m backend.storage init --dir {d} once the external volume is mounted"
            )
    if s.production and not s.managed_dirs:
        warnings.append(
            f"SR_STORAGE_DIR is not set: databases default to {s.storage_dir}"
        )
    dirs = sorted({db.path.parent for db in st.databases.values()})
    report["directories"] = {}
    for d in dirs:
        entry = {"exists": d.is_dir()}
        if d.is_dir():
            fstype, volume = filesystem(d)
            usage = shutil.disk_usage(d)
            entry.update(
                filesystem=fstype,
                volume=volume,
                internal_disk=_device(d) == internal,
                free_gb=round(usage.free / 1e9, 1),
            )
            if entry["internal_disk"] and s.production:
                warnings.append(f"{d} is on the internal system disk")
            if usage.free < 20e9:
                warnings.append(f"{d}: only {usage.free / 1e9:.1f} GB free")
            snapdir = d / ".snapshots"
            if d not in s.managed_dirs or (d / storage_config.MARKER).is_file():
                snapdir.mkdir(exist_ok=True)
            if snapdir.is_dir():
                entry["clone_supported"] = clone_supported(snapdir)
                removed, freed = collect_orphan_snapshots(snapdir)
                left = [p for p in snapdir.iterdir() if ".duckdb" in p.name]
                entry["snapshots"] = {
                    "orphans_removed": removed,
                    "orphan_bytes_freed": freed,
                    "live_files": len(left),
                    "live_bytes": sum(
                        p.stat().st_blocks * 512 for p in left if p.exists()
                    ),
                }
                if s.snapshot_mode == "clone" and entry["clone_supported"] is False:
                    warnings.append(
                        f"{d} ({fstype}) cannot clone files: SR_STORAGE_SNAPSHOTS=clone falls back to "
                        f"locked reads (the portable default); set SR_STORAGE_SNAPSHOTS=locked to "
                        f"silence this"
                    )
            entry["locks_work"] = (
                locks_work(d)
                if (d not in s.managed_dirs or (d / storage_config.MARKER).is_file())
                else None
            )
            if entry["locks_work"] is False:
                problems.append(
                    f"{d} ({fstype}): file locks are not enforced between processes; DuckDB and the "
                    f"storage layer cannot keep two writers apart there"
                )
        report["directories"][str(d)] = entry
    for name, path in (("lock_dir", s.lock_dir), ("temp_dir", s.temp_dir)):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / f".write-probe.{os.getpid()}"
            probe.write_text("x")
            probe.unlink()
        except OSError as exc:
            problems.append(f"{name} {path} is not writable: {exc}")
            continue
        if s.production and any(
            _device(path) == _device(d) and _device(d) != internal for d in dirs
        ):
            warnings.append(
                f"{name} {path} is on the database volume; it belongs on the internal SSD"
            )
    try:
        ram = int(
            subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
        )
        report["settings"]["ram_gib"] = round(ram / 2**30, 1)
        if s.memory_budget > ram * 0.4:
            warnings.append(
                f"SR_STORAGE_MEMORY_BUDGET {s.memory_budget / 2**30:.1f} GiB exceeds 40% of RAM"
            )
    except Exception:
        pass
    report["databases"] = {}
    for name, db in sorted(st.databases.items()):
        entry = _database_files(db)
        if db.engine == "duckdb" and entry["wal_bytes"] > 4 * max(
            s.checkpoint_bytes, s.handover_checkpoint_bytes
        ):
            warnings.append(
                f"{name}: WAL is {entry['wal_bytes'] / 1e6:.0f} MB (automatic checkpoints are not keeping "
                f"up, or a writer holds the database for long transactions)"
            )
        if s.fsync_mode != "full" and s.production:
            warnings.append(
                "SR_STORAGE_FSYNC is not full: on macOS a commit may stay in the drive cache on power loss"
            )
        if available and db.path.exists():
            try:
                if db.engine == "duckdb":
                    with db._read_cursor(
                        ensure_schema=False
                    ) as con:  # snapshot read: never migrates
                        done = migrations.applied(con)
                else:
                    con = db._open_sqlite(read_only=True)
                    try:
                        done = migrations.applied(con)
                    finally:
                        con.close()
                steps = db.steps()
                entry["schema"] = {
                    "applied": len(done),
                    "pending": len(migrations.pending(steps, done)),
                    "problems": migrations.check(steps, done),
                }
                if entry["schema"]["problems"]:
                    problems.append(
                        f"{name}: schema: {'; '.join(entry['schema']['problems'])}"
                    )
            except StorageError as exc:
                problems.append(f"{name}: {exc}")
            except Exception as exc:
                problems.append(f"{name}: cannot read: {type(exc).__name__}: {exc}")
        report["databases"][name] = entry
    report.update(ok=not problems, problems=problems, warnings=warnings)
    return report
