"""Consistent backups of every database of one application root, their verification, and restores.

    python -m backend.storage backup  --dir DEST [--clone-only]        -> DEST/oil-storage-<UTC stamp>/
    python -m backend.storage verify  --dir BACKUP
    python -m backend.storage restore --dir BACKUP --target NEW_EMPTY_DIR

A backup holds one file per database and a MANIFEST.json:

* **DuckDB databases** are frozen like snapshot reads: under the database's shared lock (no writer process has the
  file open, so no commit, checkpoint or WAL truncation is in progress) the file and its WAL are cloned
  directly into the backup staging directory when the destination supports a same-volume clone. They are
  otherwise streamed there under the same lock (writers of that database wait during the copy, which is
  logged as ``backup_copy_locked``; run backups outside capture hours). The private copy is then opened
  read-write and checkpointed, folding the committed WAL into it.
  ``--clone-only`` refuses to copy.
* **system.sqlite** is copied with SQLite's online backup API (a consistent transaction snapshot, WAL included).
* **Configuration and manifests**: the storage layout (config/storage.json), the resolved storage settings, the
  ``current.json`` publication manifests under data/ and the code revision, so a restore knows what it restores.

Every database gets a content summary: per table, the row count and an order-independent checksum of all row
values (DuckDB: ``sum(hash(row))``; SQLite: the same over the row's repr), plus the applied schema migrations.
``verify`` recomputes them from the backup files (and SHA-256 of every file); ``restore`` verifies the backup,
copies it into a new, empty directory (never a configured live database directory), writes the storage marker and
verifies the restored files against the manifest again. Point SR_STORAGE_DIR at the restored directory to use it.
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory

import duckdb


from . import config as storage_config
from .engine import connect_duckdb
from backend.storage.datasets import sha256_file

FORMAT = 2
MANIFEST = "MANIFEST.json"


def _quiet(con):
    """No progress bar: the CLI prints its report as JSON on stdout (deploy/storage/backup-storage.sh parses it)."""
    con.execute("SET enable_progress_bar = false")
    return con


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


def duckdb_summary(path, *, main_only=False):
    """{'tables': {name: {'rows', 'checksum'}}, 'migrations': [...]} of a DuckDB file (opened read-only)."""
    con = _quiet(connect_duckdb(path, read_only=True))
    try:
        schemas = " AND table_schema = 'main'" if main_only else ""
        tables = con.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_catalog = current_database() AND table_type = 'BASE TABLE'"
            + schemas
            + " ORDER BY table_schema, table_name"
        ).fetchall()
        out = {}
        for schema, table in tables:
            qualified = f"{_q(schema)}.{_q(table)}"
            rows, checksum = con.execute(
                f"SELECT count(*), coalesce(sum(hash(x))::HUGEINT, 0) FROM {qualified} x"
            ).fetchall()[0]
            key = table if main_only else qualified
            out[key] = {"rows": int(rows), "checksum": str(checksum)}
        migrations = []
        if ("main", "_schema_migrations") in tables:
            migrations = [
                f"{c}/{v}:{s}"
                for c, v, s in con.execute(
                    "SELECT component, version, checksum FROM _schema_migrations ORDER BY component, version"
                ).fetchall()
            ]
        return {"tables": out, "migrations": migrations}
    finally:
        con.close()


def sqlite_summary(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        check = con.execute("PRAGMA integrity_check").fetchall()
        tables = [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        out = {}
        for t in tables:
            rows = 0
            checksum = 0
            for row in con.execute(f"SELECT * FROM {_q(t)}"):
                rows += 1
                checksum = (
                    checksum
                    + int.from_bytes(
                        hashlib.sha256(repr(row).encode()).digest()[:8], "big"
                    )
                ) % 2**64
            out[t] = {"rows": rows, "checksum": str(checksum)}
        return {"tables": out, "integrity": [r[0] for r in check]}
    finally:
        con.close()


def sync_path(path):
    """Flush a written file, or the entries of a directory, to the drive."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy(src, dst):
    """Clone when possible (same APFS volume), else stream; fsync the result."""
    try:
        from .engine import clone_file

        clone_file(src, dst)
    except OSError:
        shutil.copyfile(src, dst)
    fd = os.open(dst, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _revision(root):
    try:
        return (
            subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
            or None
        )
    except Exception:
        return None


def _freeze_duckdb(db, work, copy_fallback):
    """Frozen, checkpointed single-file copy of ``db`` in ``work``; None when the database has no file."""
    # Freeze directly into the backup staging directory. In particular, an
    # off-disk backup only reads the source volume and checkpoints on the target.
    target = work / db.path.name
    if db.freeze_to(target, copy_fallback=copy_fallback) is None:
        return None
    wal = Path(str(target) + ".wal")
    con = _quiet(connect_duckdb(target))
    try:
        con.execute("CHECKPOINT")
    finally:
        con.close()
    if wal.exists():
        raise RuntimeError(
            f"{db.name}: WAL still present after checkpointing the frozen copy"
        )
    fd = os.open(target, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return target


def create(
    st,
    dest,
    copy_fallback=True,
    include_manifests=True,
    databases=None,
    label="oil-storage",
):
    """Back up every database of ``st`` (or only ``databases``) into a new directory below ``dest``; returns its path."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    final = Path(dest) / f"{label}-{stamp}"
    work = Path(dest) / f".{label}-{stamp}.partial"
    work.mkdir(parents=True)
    manifest = {
        "format": FORMAT,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "root": str(st.root),
        "storage_dir": str(st.settings.storage_dir),
        "revision": _revision(st.root),
        "versions": {
            "duckdb": duckdb.__version__,
            "sqlite": sqlite3.sqlite_version,
            "python": platform.python_version(),
        },
        "snapshot_mode": st.settings.snapshot_mode,
        "databases": {},
        "files": {},
    }
    try:
        for name in sorted(databases if databases is not None else st.databases):
            db = st.database(name)
            entry = {"engine": db.engine, "file": db.path.name, "source": str(db.path)}
            if db.engine == "duckdb":
                target = _freeze_duckdb(db, work, copy_fallback)
                if target is not None:
                    entry.update(duckdb_summary(target))
            else:
                db._prepare_dir()
                if db.path.exists():
                    target = work / db.path.name
                    src = sqlite3.connect(
                        f"file:{db.path}?mode=ro",
                        uri=True,
                        timeout=st.settings.lock_timeout,
                    )
                    dst = sqlite3.connect(target)
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                        src.close()
                    entry.update(sqlite_summary(target))
                    if entry["integrity"] != ["ok"]:
                        raise RuntimeError(
                            f"{name}: integrity_check of the backup copy: {entry['integrity']}"
                        )
                else:
                    target = None
            if target is None:
                entry["absent"] = True
            else:
                entry["bytes"] = target.stat().st_size
                entry["sha256"] = sha256_file(target)
            manifest["databases"][name] = entry
        layout = (
            Path(os.environ.get("SR_STORAGE_CONFIG") or storage_config.DEFAULT_LAYOUT)
            if st.settings.production
            else storage_config.DEFAULT_LAYOUT
        )
        extra = {"config/storage.json": st.root / layout.expanduser()}
        if include_manifests:
            data = Path(st.root) / "data"
            if data.is_dir():
                for p in sorted(data.rglob("current.json")):
                    extra[f"manifests/{p.relative_to(st.root)}"] = p
        for rel, src in extra.items():
            if src.is_file():
                dst = work / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                manifest["files"][rel] = sha256_file(dst)
        (work / "settings.json").write_text(
            json.dumps(
                {
                    "storage_dir": str(st.settings.storage_dir),
                    "lock_dir": str(st.settings.lock_dir),
                    "archive_dir": str(st.settings.archive_root),
                    "backup_dir": str(default_dir(st)),
                    "temp_dir": str(st.settings.temp_dir),
                    "memory_budget": st.settings.memory_budget,
                    "snapshot_mode": st.settings.snapshot_mode,
                    "databases": {n: str(d.path) for n, d in st.databases.items()},
                    "environment": {
                        k: v
                        for k, v in os.environ.items()
                        if k.startswith("SR_STORAGE_")
                    },
                },
                indent=2,
            )
        )
        manifest["files"]["settings.json"] = sha256_file(work / "settings.json")
        (work / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True))
        for path in (work / "settings.json", work / MANIFEST, work):
            sync_path(path)
        os.rename(
            work, final
        )  # complete backups only ever appear under their final name
        sync_path(final.parent)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return final


def _comparable(tables, same_engine):
    """DuckDB's hash() may change between releases. Then row counts decide, beside the SHA-256 of the whole file."""
    if same_engine:
        return tables
    return {name: table["rows"] for name, table in tables.items()}


def verify(backup, manifest_path=None, files_dir=None):
    """{'ok': bool, 'problems': [...], 'databases': {name: rows}} for a backup directory (see verify_restored)."""
    backup = Path(backup)
    files_dir = Path(files_dir) if files_dir else backup
    problems = []
    try:
        manifest = json.loads(Path(manifest_path or backup / MANIFEST).read_text())
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "problems": [f"manifest unreadable: {exc}"],
            "databases": {},
        }
    if manifest.get("format") not in (1, FORMAT):
        problems.append(f"unknown backup format {manifest.get('format')!r}")
    rows = {}
    for name, entry in manifest["databases"].items():
        path = backup / entry["file"]
        if entry.get("absent"):
            if path.exists():
                problems.append(f"{name}: file present but recorded as absent")
            continue
        if not path.is_file():
            problems.append(f"{name}: {entry['file']} missing")
            continue
        if sha256_file(path) != entry["sha256"]:
            problems.append(f"{name}: SHA-256 mismatch")
            continue
        if Path(str(path) + ".wal").exists():
            problems.append(f"{name}: unexpected WAL file next to the backup copy")
        try:
            if entry["engine"] == "duckdb":
                summary = duckdb_summary(path, main_only=manifest["format"] == 1)
            else:
                summary = sqlite_summary(path)
        except Exception as exc:
            problems.append(f"{name}: cannot open: {exc}")
            continue
        if entry["engine"] == "sqlite" and summary.get("integrity") != ["ok"]:
            problems.append(f"{name}: integrity_check {summary.get('integrity')}")
        written_by = manifest.get("versions", {}).get("duckdb", duckdb.__version__)
        same_engine = entry["engine"] != "duckdb" or written_by == duckdb.__version__
        found = _comparable(summary["tables"], same_engine)
        expected = _comparable(entry["tables"], same_engine)
        if found != expected:
            diff = sorted(
                t for t in set(found) | set(expected) if found.get(t) != expected.get(t)
            )
            problems.append(
                f"{name}: table contents differ from the manifest: {diff[:10]}"
            )
        if entry["engine"] == "duckdb" and summary["migrations"] != entry["migrations"]:
            problems.append(f"{name}: schema migrations differ from the manifest")
        rows[name] = sum(t["rows"] for t in summary["tables"].values())
    for rel, digest in manifest.get("files", {}).items():
        p = files_dir / rel
        if not p.is_file() or sha256_file(p) != digest:
            problems.append(f"file {rel}: missing or modified")
    return {"ok": not problems, "problems": problems, "databases": rows}


def restore(st, backup, target):
    """Verify ``backup`` and restore it into the new, empty directory ``target``; returns the verification report."""
    backup, target = Path(backup), Path(target).expanduser()
    live = {Path(os.path.realpath(d.path.parent)) for d in st.databases.values()}
    if (
        Path(os.path.realpath(target)) in live
        and target.exists()
        and any(target.iterdir())
    ):
        raise RuntimeError(
            f"refusing to restore into a configured live database directory: {target}"
        )
    if target.exists() and any(target.iterdir()):
        raise RuntimeError(f"restore target {target} is not empty")
    report = verify(backup)
    if not report["ok"]:
        raise RuntimeError(
            "backup failed verification: " + "; ".join(report["problems"])
        )
    manifest = json.loads((backup / MANIFEST).read_text())
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".restore-", dir=target.parent) as work:
        staging = Path(work) / "storage"
        staging.mkdir(mode=0o700)
        for entry in manifest["databases"].values():
            if not entry.get("absent"):
                _copy(backup / entry["file"], staging / entry["file"])
        for rel in list(manifest.get("files", {})) + [MANIFEST]:
            dst = staging / "_backup" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(backup / rel, dst)
        restored = verify_restored(staging)
        if not restored["ok"]:
            raise RuntimeError(
                "restored files differ from the backup: "
                + "; ".join(restored["problems"])
            )
        (staging / storage_config.MARKER).write_text(
            json.dumps(
                {
                    "restored_from": str(backup),
                    "restored_at": datetime.now(timezone.utc).isoformat(),
                    "backup_created_at": manifest["created_at"],
                }
            )
        )
        # Publish only a fully verified directory. rename refuses a nonempty
        # destination even if it became occupied during the restore.
        os.rename(staging, target)
    return restored


def verify_restored(target):
    """Verify a restored directory: databases at the top level, the backup's manifest and files under _backup/."""
    target = Path(target)
    return verify(
        target,
        manifest_path=target / "_backup" / MANIFEST,
        files_dir=target / "_backup",
    )


def default_dir(st):
    """Destination shared by scheduled and pre-migration backups."""
    return st.settings.backup_dir or st.settings.archive_root / "backups"


def protected_migrate(st, names, backup_dir=None, log=print, *, skip_backup=False):
    """Check all requested databases before migrating any, then back up pending production databases by default."""
    pending = {}
    for name in names:
        steps = st.database(name).pending_steps()
        if steps:
            pending[name] = steps
    if not pending:
        return dict(migrated={}, backup=None)
    backup = None
    if st.settings.production and not skip_backup:
        dest = Path(backup_dir) if backup_dir else default_dir(st)
        if not dest.is_dir():
            raise RuntimeError(
                f"pre-migration backup directory {dest} does not exist; nothing was migrated "
                "(pass --dir, set SR_STORAGE_BACKUP_DIR, or --no-backup to migrate without one)"
            )
        backup = create(
            st,
            dest,
            databases=sorted(pending),
            include_manifests=False,
            label="pre-migration",
        )
        report = verify(backup)
        if not report["ok"]:
            raise RuntimeError(
                f"pre-migration backup {backup} failed verification; nothing was migrated: "
                + "; ".join(report["problems"])
            )
        log(f"pre-migration backup verified: {backup}")
    for name in sorted(pending):
        st.database(name).migrate()
    return dict(
        migrated={n: [f"{c}/{v}" for c, v in steps] for n, steps in pending.items()},
        backup=str(backup) if backup else None,
    )
