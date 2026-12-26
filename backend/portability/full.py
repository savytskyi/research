"""Full backup: the verified database set of backend/storage/backup.py plus everything else that is irreplaceable.

  DEST/oil-storage-<stamp>/            databases, MANIFEST.json (python -m backend.storage verify)
      research/MANIFEST.json           components, exclusions, checksums of the two files below
      research/configuration.zip       configuration backup (backend/portability/bundle.py)
      research/files.jsonl             one row per file: base, path, size, object
  DEST/objects/<2 hex>/<sha256>        file contents, shared by all backups below DEST

A file is stored once however many backups contain it, so later backups copy only what changed. Without Research, copy
``objects/<first two characters>/<object>`` to the path of each row.

Order matters: checkpoints are copied before the databases and archives they describe. A restored checkpoint can then
only be older than the restored data. Collectors repeat a little work and never skip a period.
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3

import duckdb

from backend.common.file_lock import state_lock
from backend.storage import backup as storage_backup

from . import PortabilityError, bundle, inventory, plugins, snapshot

FORMAT = "savytskyi-research-full"
VERSION = 1
PART = "research"
UNFINISHED = "unfinished-oil-storage"
UNVERIFIED = "UNVERIFIED"
VERIFIED = "VERIFIED"
FREE_MARGIN = 2 * 10**9


def sets(dest):
    """Backup directories below ``dest``, newest first."""
    return sorted(
        (p for p in Path(dest).glob("oil-storage-*") if p.is_dir()), reverse=True
    )


def manifest(backup):
    path = Path(backup) / PART / "MANIFEST.json"
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise PortabilityError(f"{path} is unreadable") from error
    if value.get("format") != FORMAT:
        raise PortabilityError(f"{Path(backup).name} is not a Research backup")
    if value.get("version") != VERSION:
        raise PortabilityError("This backup needs a newer version of Research")
    return value


def rows(backup):
    path = Path(backup) / PART / "files.jsonl"
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                row = json.loads(line)
                relative = Path(row["path"])
                if relative.is_absolute() or ".." in relative.parts:
                    raise PortabilityError(f"{path.name} contains an unsafe path")
                yield row
    except (OSError, ValueError, KeyError) as error:
        if isinstance(error, PortabilityError):
            raise
        raise PortabilityError(f"{path} is unreadable or incomplete") from error


def object_path(dest, digest):
    if len(digest) != 64 or not set(digest) <= set("0123456789abcdef"):
        raise PortabilityError("The backup contains an invalid object name")
    return Path(dest) / "objects" / digest[:2] / digest


def _source_stamp(path):
    stamp = []
    for name in (str(path), f"{path}-wal", f"{path}.wal"):
        try:
            info = os.stat(name)
            stamp.append([info.st_size, info.st_mtime_ns])
        except FileNotFoundError:
            stamp.append(None)
    return stamp


def _stored(path, size):
    try:
        return path.stat().st_size == size
    except FileNotFoundError:
        return False


def _store_file(source, dest, scratch, near=None):
    """Copy one file into the object store; returns (digest, size)."""
    kind = snapshot.engine(source)
    if kind:
        snapshot.copy(source, scratch, near)
        digest = snapshot.sha256(scratch)
    else:
        for _ in range(snapshot.ATTEMPTS):
            before = snapshot._stamp(source)
            value = hashlib.sha256()
            with open(source, "rb") as reader, open(scratch, "wb") as writer:
                while block := reader.read(1 << 22):
                    value.update(block)
                    writer.write(block)
                writer.flush()
                os.fsync(writer.fileno())
            if snapshot._stamp(source) == before:
                break
        else:
            raise PortabilityError(
                f"{Path(source).name} kept changing while it was copied"
            )
        digest = value.hexdigest()
    size = scratch.stat().st_size
    target = object_path(dest, digest)
    if _stored(target, size):
        scratch.unlink()
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(scratch, target)
    return digest, size


class _Collector:
    def __init__(self, dest, previous, progress, near):
        self.near = Path(near)
        self.near.mkdir(parents=True, exist_ok=True)
        self.dest, self.progress = Path(dest), progress
        self.previous = previous
        self.rows, self.problems = [], []
        self.copied = 0
        self.scratch = self.dest / "objects" / f".incoming-{os.getpid()}"
        self.scratch.parent.mkdir(parents=True, exist_ok=True)

    def add(self, component, base, relative, path):
        key = f"{base}:{relative}"
        if snapshot.is_sidecar(path):
            return
        try:
            stamp = _source_stamp(path)
            known = self.previous.get(key)
            if (
                known
                and known["stamp"] == stamp
                and _stored(object_path(self.dest, known["object"]), known["size"])
            ):
                digest, size = known["object"], known["size"]
            else:
                digest, size = _store_file(path, self.dest, self.scratch, self.near)
                self.copied += size
        except FileNotFoundError:
            return  # removed while the backup ran: temporary by nature
        except (OSError, PortabilityError, sqlite3.Error, duckdb.Error) as error:
            # One unusable file is reported and does not cost the rest of the backup.
            self.problems.append(f"{key}: {error}")
            return
        finally:
            self.scratch.unlink(missing_ok=True)
        self.rows.append(
            dict(
                component=component,
                base=base,
                path=relative,
                size=size,
                object=digest,
                stamp=stamp,
                mode=0o600 if base == "state" else 0o644,
            )
        )
        self.progress(files=len(self.rows), copied_bytes=self.copied, current=key)


def _previous(dest):
    for path in sets(dest):
        if (path / PART / "files.jsonl").is_file():
            try:
                return {f"{r['base']}:{r['path']}": r for r in rows(path)}
            except PortabilityError:
                continue
    return {}


def _last_complete(dest):
    return next(
        (path for path in sets(dest) if _state(path) in ("verified", "complete")), None
    )


def _lost_since(last, missing):
    """Problems for storage that the last complete backup has and this one cannot read. Without them, a backup made
    while a disk is disconnected would count as complete, and retention would remove the last copy of its files."""
    if last is None or not missing:
        return []
    saved = {row["base"] for row in rows(last)} & missing.keys()
    return [
        f"{base}: {missing[base]} is not available, but {last.name} contains files from it. Reconnect the storage, "
        "or create an empty folder there if it was removed on purpose"
        for base in sorted(saved)
    ]


def _lost_databases(last, backup):
    if last is None:
        return []

    def present(path):
        value = json.loads((path / storage_backup.MANIFEST).read_text())
        return {n for n, e in value["databases"].items() if not e.get("absent")}

    return [
        f"{name}: the database file is missing, but {last.name} contains it"
        for name in sorted(present(last) - present(backup))
    ]


def _source_groups(st, dest, skip_same_device):
    """Archive components to copy, those that would only be duplicated on their own disk, and unavailable folders."""
    target = inventory.device(dest)
    included, excluded, missing = [], [], {}
    for base, path in inventory.bases(st).items():
        # Databases have their own snapshots; state and config are always copied.
        if base in ("state", "config", "database"):
            continue
        if not Path(path).is_dir():
            missing[base] = path
            if base in ("data", "reports"):
                excluded.append(
                    dict(
                        base=base,
                        path=str(path),
                        reason="The storage location is not available",
                    )
                )
            continue
        if skip_same_device and inventory.device(path) == target:
            excluded.append(
                dict(
                    base=base,
                    path=os.path.realpath(path),
                    reason="Already on the backup disk: a copy there would not protect it",
                )
            )
            continue
        included.append(base)
    return included, excluded, missing


def create(
    st, dest, *, credentials=None, skip_same_device=False, progress=lambda **_: None
):
    """Create a full backup below ``dest`` and return its directory. ``credentials`` None includes them when a
    recovery passphrase is set."""
    from backend.common import sealed

    dest = Path(dest)
    if not dest.is_dir():
        raise PortabilityError(f"The backup destination {dest} is not available")
    for base, path in inventory.bases(st).items():
        if base in ("state", "data", "reports") and os.path.realpath(dest).startswith(
            os.path.realpath(path) + os.sep
        ):
            component = inventory.classify(
                base,
                Path(os.path.realpath(dest))
                .relative_to(os.path.realpath(path))
                .as_posix(),
            )
            if component and component["kind"] == "authoritative":
                raise PortabilityError(
                    "Choose a backup destination outside the data being backed up"
                )
    if credentials is None:
        credentials = sealed.envelope(st.root) is not None
    with state_lock("portability_backup", blocking=False, root=st.root) as free:
        if not free:
            raise PortabilityError("Another backup is running")
        return _create(st, dest, credentials, skip_same_device, progress)


def _links(collector, excluded, skip_same_device):
    """Linked files belong to another place. They are named, and are a problem unless that place is safe to skip."""
    target = inventory.device(collector.dest)

    def found(base, relative, path):
        real = os.path.realpath(path)
        if skip_same_device and inventory.device(real) == target:
            excluded.append(
                dict(
                    base=f"{base}/{relative}",
                    path=real,
                    reason="Link to files already on the backup disk",
                )
            )
        else:
            collector.problems.append(
                f"{base}:{relative} is a link to {real}, which is not backed up"
            )

    return found


def _create(st, dest, credentials, skip_same_device, progress):
    # Left by a run that was killed; the lock guarantees that no other run is using them.
    for pattern in (f"{UNFINISHED}-*", f".{UNFINISHED}-*.partial"):
        for leftover in dest.glob(pattern):
            shutil.rmtree(leftover)
    needed = sum(
        db.path.stat().st_size for db in st.databases.values() if db.path.exists()
    )
    if shutil.disk_usage(dest).free < needed + FREE_MARGIN:
        raise PortabilityError(
            f"The backup needs at least {(needed + FREE_MARGIN) / 1e9:.1f} GB free on {dest}"
        )
    for leftover in (dest / "objects").glob(".incoming-*"):
        leftover.unlink(missing_ok=True)
    started = datetime.now(timezone.utc)
    collector = _Collector(
        dest, _previous(dest), progress, Path(st.root) / "state/portability/tmp"
    )
    included, excluded, missing = _source_groups(st, dest, skip_same_device)
    last = _last_complete(dest)
    collector.problems += _lost_since(last, missing)

    for folder in inventory.unused_flow(st):
        excluded.append(
            dict(
                base="flow",
                path=folder,
                reason="Not used by the current storage settings",
            )
        )
    registry = plugins.registry(st.root)
    walk = dict(
        found_link=_links(collector, excluded, skip_same_device),
        failed=collector.problems.append,
    )

    progress(stage="Settings and checkpoints")
    with bundle.temporary() as work:
        configuration = bundle.create(
            st, work, credentials=credentials, registry=registry
        ).read_bytes()
    for component, base, relative, path in inventory.walk(
        st, ("authoritative",), ("state",), **walk
    ):
        collector.add(component["id"], base, relative, path)

    progress(stage="Databases")
    backup = storage_backup.create(st, dest, label=UNFINISHED)
    collector.problems += _lost_databases(last, backup)

    progress(stage="Plugins")
    plugin_rows = _add_plugins(st, collector, registry)
    for base in included:
        progress(stage=f"Archives: {base}")
        for component, name, relative, path in inventory.walk(
            st, ("authoritative",), (base,), **walk
        ):
            collector.add(component["id"], name, relative, path)
        if not inventory.bases(st)[base].is_dir():
            collector.problems.append(f"{base}: the storage was disconnected")

    progress(stage="Finishing")
    work = backup / f"{PART}.partial"
    work.mkdir()
    with (work / "files.jsonl").open("w", encoding="utf-8") as handle:
        for row in collector.rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    (work / "configuration.zip").write_bytes(configuration)
    totals = {}
    for row in collector.rows:
        total = totals.setdefault(row["component"], dict(files=0, bytes=0))
        total["files"] += 1
        total["bytes"] += row["size"]
    not_copied = [
        dict(id=c["id"], name=c["name"], reason=c["loss"])
        for c in inventory.catalog()["components"]
        if c["kind"] in ("derived", "temporary")
    ]
    value = dict(
        format=FORMAT,
        version=VERSION,
        created_at=started.isoformat(),
        finished_at=datetime.now(timezone.utc).isoformat(),
        app_version=bundle.app_version(),
        app_revision=bundle.revision(),
        credentials="encrypted" if credentials else "excluded",
        components=totals,
        plugins=plugin_rows,
        copied_bytes=collector.copied,
        excluded=excluded,
        not_copied=not_copied,
        problems=collector.problems,
        files={
            name: snapshot.sha256(work / name)
            for name in ("files.jsonl", "configuration.zip")
        },
    )
    (work / "MANIFEST.json").write_text(json.dumps(value, indent=2, sort_keys=True))
    for path in (work / "MANIFEST.json", work):
        storage_backup.sync_path(path)
    os.rename(work, backup / PART)
    storage_backup.sync_path(backup)
    # Only a set with every part gets the name of a backup.
    final = dest / backup.name.replace(UNFINISHED, "oil-storage", 1)
    os.rename(backup, final)
    storage_backup.sync_path(dest)
    return final


def _installed(entry):
    return (entry.get("release") or {}).get("revision"), entry.get("generation")


def _add_plugins(st, collector, registry):
    result = []
    for key, entry in sorted(registry.items()):
        manifest_ = (entry.get("release") or {}).get("manifest", {})
        if entry.get("release"):
            package = plugins.release_dir(st.root, key, entry)
            if not package.is_dir():
                collector.problems.append(
                    f"plugin {key}: the installed package is missing"
                )
            for relative, path in plugins.files(
                package, failed=collector.problems.append
            ):
                collector.add(
                    f"plugin:{key}", "plugin", f"{key}/release/{relative}", path
                )
        skipped = plugins.exclusions(manifest_)
        for relative, path in plugins.files(
            plugins.data_dir(st.root, key, entry), skipped, collector.problems.append
        ):
            collector.add(f"plugin:{key}", "plugin", f"{key}/data/{relative}", path)
        result.append(
            dict(
                id=key,
                version=manifest_.get("version"),
                enabled=bool(entry.get("enabled")),
                excluded=list(skipped),
            )
        )
    now = plugins.registry(st.root)
    for key in sorted(registry.keys() | now.keys()):
        if _installed(registry.get(key, {})) != _installed(now.get(key, {})):
            collector.problems.append(f"plugin {key} was changed during the backup")
    return result


def verify(backup, *, quick=False, progress=lambda **_: None):
    """{'ok', 'problems', 'databases', 'files', 'excluded'}; ``quick`` checks presence and size, not contents."""
    backup = Path(backup)
    problems, seen, count = [], set(), 0
    if not backup.is_dir():
        raise PortabilityError(f"{backup} does not exist")
    value = manifest(backup)
    if value is None:
        problems.append(
            "Incomplete: settings, checkpoints and plugins are missing (databases only)"
        )
    else:
        for name, digest in value["files"].items():
            path = backup / PART / name
            if not path.is_file() or snapshot.sha256(path) != digest:
                problems.append(f"{name}: missing or modified")
        if not problems:
            bundle.read(backup / PART / "configuration.zip")
            for row in rows(backup):
                count += 1
                if row["object"] in seen:
                    continue
                seen.add(row["object"])
                path = object_path(backup.parent, row["object"])
                if not path.is_file() or path.stat().st_size != row["size"]:
                    problems.append(f"{row['base']}:{row['path']}: contents missing")
                elif not quick and snapshot.sha256(path) != row["object"]:
                    problems.append(f"{row['base']}:{row['path']}: contents damaged")
                    _set_aside(path)
                progress(stage="Checking files", files=count)
        problems += [f"not backed up: {p}" for p in value["problems"]]
    progress(stage="Checking databases")
    databases = _quick_databases(backup) if quick else storage_backup.verify(backup)
    problems += databases["problems"]
    if value is not None and (problems or not quick):
        _mark(backup, not problems)
    return dict(
        ok=not problems,
        problems=problems[:50],
        databases=databases["databases"],
        files=count,
        excluded=(value or {}).get("excluded", []),
        credentials=(value or {}).get("credentials", "excluded"),
        quick=quick,
    )


def _mark(backup, good):
    """Record the result beside the backup: cleanup never relies on a backup that was not read back in full."""
    try:
        (backup / PART / (UNVERIFIED if good else VERIFIED)).unlink(missing_ok=True)
        (backup / PART / (VERIFIED if good else UNVERIFIED)).touch()
    except OSError:
        pass  # a read-only backup is left as it is


def _set_aside(path):
    """The next backup stores a good copy again. A read-only backup is left as it is."""
    try:
        os.replace(path, path.with_name(f"{path.name}.damaged"))
    except OSError:
        pass


def _quick_databases(backup):
    try:
        value = json.loads((backup / storage_backup.MANIFEST).read_text())
    except (OSError, ValueError):
        return dict(
            problems=["The database manifest is missing or unreadable"], databases={}
        )
    problems, counts = [], {}
    for name, entry in value["databases"].items():
        if entry.get("absent"):
            continue
        path = backup / entry["file"]
        if not path.is_file() or path.stat().st_size != entry["bytes"]:
            problems.append(f"{name}: database copy missing or incomplete")
        counts[name] = sum(t["rows"] for t in entry["tables"].values())
    return dict(problems=problems, databases=counts)


def _state(path):
    """'verified', 'complete' (never read back in full), 'incomplete' or 'databases' (python -m backend.storage backup)."""
    if not (path / PART).is_dir():
        return "databases"
    try:
        value = manifest(path)
    except PortabilityError:
        return "incomplete"
    bad = value is None or value["problems"] or (path / PART / UNVERIFIED).exists()
    if bad:
        return "incomplete"
    return "verified" if (path / PART / VERIFIED).exists() else "complete"


def _to_keep(states, keep):
    """Newest ``keep`` complete backups, topped up with older database-only ones. Of the incomplete ones only the
    newest is kept, and only while it is newer than every complete backup; without any complete backup, ``keep``.
    The newest verified backup always stays, also when newer ones were written but not verified."""
    names = [path for path, _ in states]
    verified = [path for path, state in states if state == "verified"]
    complete = [path for path, state in states if state in ("verified", "complete")]
    databases = [path for path, state in states if state == "databases"]
    incomplete = [path for path, state in states if state == "incomplete"]
    if not complete:
        return {*databases[:keep], *incomplete[:keep]}
    # Without a verified backup the database backups, which were verified when they were made, are not given up.
    known_good = verified[:1] or databases[:1]
    kept = complete[:keep]
    kept += databases[: keep - len(kept)]
    newer = [p for p in incomplete if names.index(p) < names.index(complete[0])]
    return {*kept, *known_good, *newer[:1]}


def prune(st, dest, keep):
    """Remove backups beyond ``keep``, then file contents that no remaining backup refers to. Returns freed bytes."""
    if keep < 1:
        raise PortabilityError("Keep at least one backup")
    dest = Path(dest)
    with state_lock("portability_backup", blocking=False, root=st.root) as free:
        if not free:
            raise PortabilityError("Another backup is running")
        states = [(path, _state(path)) for path in sets(dest)]
        kept = _to_keep(states, keep)
        # Reading every remaining index first: an unreadable one stops the cleanup.
        used = {
            row["object"]
            for path in kept
            if (path / PART / "files.jsonl").is_file()
            for row in rows(path)
        }
        for path, _ in states:
            if path not in kept:
                shutil.rmtree(path)
        removed = 0
        for path in (dest / "objects").glob("??/*"):
            if path.name not in used:
                removed += path.stat().st_size
                path.unlink()
        return removed
