"""Restore a configuration or full backup into this installation.

``plan`` changes nothing and reports what ``run`` would do. ``run`` can be repeated after an interruption: finished
databases and files are recognised by their checksums. It never deletes: databases go into a new directory, and any
other file it replaces is first moved to ``state/portability/pre-restore-<stamp>``.

From the first change until ``release`` succeeds, ``state/restore_hold.json`` keeps the scheduler and every provider
off, so nothing collects into storage that has not been validated. Restored plugins stay disabled.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess

import backend.storage as storage
from backend.common import app_settings, data_providers, sealed
from backend.common.common import atomic_write_json, read_json
from backend.common.file_lock import state_lock
from backend.common.paths import CHECKOUT
from backend.common.storage_local import host_layout, layout_file
from backend.storage import backup as storage_backup
from backend.storage import config as storage_config
from backend.storage import migrations
from backend.storage.engine import SchemaError

from . import (
    PortabilityError,
    bundle,
    full,
    inventory,
    plugin_runtime,
    plugins,
    snapshot,
)

JOURNAL = "state/portability/restore.json"
MAPPABLE = ("data", "reports", "archive")


def _now():
    return datetime.now(timezone.utc).isoformat()


def open_backup(source):
    """(kind, created_at, configuration members, configuration manifest) of a backup path."""
    source = Path(source).expanduser()
    if source.is_dir():
        value = full.manifest(source)
        if value is None:
            raise PortabilityError(
                f"{source.name} has databases only. Restore it with: python -m backend.storage restore"
            )
        for name, content in (
            ("configuration.zip", "configuration"),
            ("files.jsonl", "file list"),
        ):
            path = source / full.PART / name
            if not path.is_file() or snapshot.sha256(path) != value["files"][name]:
                raise PortabilityError(f"The {content} in this backup is damaged")
        config, members = bundle.read(source / full.PART / "configuration.zip")
        return "full", value["created_at"], members, config
    if not source.is_file():
        raise PortabilityError(f"{source} does not exist")
    config, members = bundle.read(source)
    return "configuration", config["created_at"], members, config


def _has_databases(st):
    return any(db.path.exists() for db in st.databases.values())


def targets(st, storage_dir=None, maps=None, run=None):
    """Directory of every base after the restore."""
    maps = {k: Path(v).expanduser() for k, v in (maps or {}).items()}
    if unknown := set(maps) - set(MAPPABLE):
        raise PortabilityError(
            f"Unknown location: {', '.join(sorted(unknown))}. Use {', '.join(MAPPABLE)}"
        )
    for name, path in maps.items():
        if not path.is_absolute():
            raise PortabilityError(
                f"The new location of {name} must be an absolute path"
            )
    current = inventory.bases(st)
    if storage_dir:
        database = Path(storage_dir).expanduser()
        if not database.is_absolute():
            raise PortabilityError("The database directory must be an absolute path")
    elif "data" in maps and current["database"].is_relative_to(current["data"]):
        database = maps["data"] / "db"
    elif _has_databases(st):
        # Existing databases stay untouched beside the restored ones.
        database = current["database"].parent / f"db-restored-{run}"
    else:
        database = current["database"]
    archive = maps.get("archive") or st.settings.archive_dir
    return {
        **current,
        **maps,
        "database": database,
        "archive": archive or database.parent,
        "flow": inventory.flow_dir(database, archive),
    }


def _destination(where, row, generations):
    if row["base"] == "plugin":
        plugin, kind, relative = row["path"].split("/", 2)
        if plugin not in generations:
            raise PortabilityError(
                f"The backup has files of an unregistered plugin: {plugin}"
            )
        return generations[plugin][kind] / relative
    component = inventory.classify(row["base"], row["path"])
    if (
        row["base"] not in where
        or component is None
        or component["kind"] != "authoritative"
    ):
        raise PortabilityError(
            f"The backup has an unexpected file: {row['base']}:{row['path']}"
        )
    return where[row["base"]] / row["path"]


def _plugin_targets(st, members, run):
    entries = json.loads(members["plugins.json"])["registry"]
    result = {}
    for key, entry in entries.items():
        release = entry.get("release")
        if not plugins.ID.fullmatch(key) or (
            release and not plugins.REVISION.fullmatch(release["revision"])
        ):
            raise PortabilityError("The backup has an invalid plugin entry")
        result[key] = {
            "data": plugins.root_dir(st.root) / "data" / key / f"restored-{run}",
            **(
                {"release": plugins.release_dir(st.root, key, entry)} if release else {}
            ),
        }
    return entries, result


def _stamp_of(created_at):
    return "".join(c for c in created_at if c.isdigit())[:14]


def _database_problems(source):
    """Databases this version cannot open: their schema is newer than the code."""
    value = json.loads((Path(source) / storage_backup.MANIFEST).read_text())
    problems, pending = [], []
    layout = storage_config.load_layout(storage_config.DEFAULT_LAYOUT)["databases"]
    for name, entry in value["databases"].items():
        if entry.get("absent"):
            continue
        if name not in layout:
            problems.append(f"Database {name} is unknown to this version of Research")
            continue
        steps = migrations.steps_for(name, entry["engine"])
        names = {(s.component, s.version): s.name for s in steps}
        done = {}
        for item in entry.get("migrations", []):  # component/version:checksum
            key, checksum = item.split(":", 1)
            component, version = key.rsplit("/", 1)
            key = component, int(version)
            done[key] = names.get(key, ""), checksum
        if entry["engine"] == "duckdb":
            problems += [f"Database {name}: {p}" for p in migrations.check(steps, done)]
            if migrations.pending(steps, done):
                pending.append(name)
    return (
        problems,
        pending,
        sum(e.get("bytes", 0) for e in value["databases"].values()),
    )


def _link_problem(st, base, path):
    current = Path(st.root) / base
    if current.is_symlink():
        return (
            None
            if os.path.realpath(current) == os.path.realpath(path)
            else (f"{base} already points to {os.path.realpath(current)}")
        )
    if current.exists() and any(current.iterdir()):
        return f"{current} already has files. Move them away before choosing another location"
    return None


def _same(a, b):
    # Storage below a linked data folder must be configured explicitly, so links are not resolved here.
    return os.path.abspath(a) == os.path.abspath(b)


def layout_problem(st, database):
    """Why the database location cannot be recorded for this installation, or None."""
    if _same(database, st.settings.storage_dir):
        return None
    if storage_config._storage_env("SR_STORAGE_DIR"):
        return f"SR_STORAGE_DIR is set in the environment. Set it to {database} and run the restore again"
    if Path(st.root).resolve() != CHECKOUT.resolve():
        return f"This installation keeps its data outside its folder. Set SR_STORAGE_DIR={database} and run the restore again"
    checkout = CHECKOUT.resolve()
    owner = host_layout(CHECKOUT).get("root")
    if (owner and Path(owner).expanduser().resolve() != checkout) or not layout_file(
        CHECKOUT
    ).resolve().is_relative_to(checkout):
        return f"{CHECKOUT} is a second checkout of another installation. Run the restore from the installation itself"
    return None


def _free_space(needs):
    problems, disks = [], {}
    for path, size in needs:
        disks.setdefault(inventory.device(path), [path, 0])[1] += size
    rows = []
    for path, size in disks.values():
        existing = Path(path)
        while not existing.exists():
            existing = existing.parent
        free = shutil.disk_usage(existing).free
        rows.append(dict(path=str(existing), needed_bytes=size, free_bytes=free))
        if free < size + 10**9:
            problems.append(
                f"Not enough free space at {existing}: {(size + 10**9) / 1e9:.1f} GB needed"
            )
    return rows, problems


def plan(st, source, *, passphrase=None, storage_dir=None, maps=None):
    """Everything a restore would do. ``problems`` prevent it; ``conflicts`` need explicit confirmation."""
    kind, created_at, members, config = open_backup(source)
    root = Path(st.root)
    problems, conflicts, notes = [], [], []
    credentials = None
    damaged = app_settings.damage(root)
    if damaged:
        conflicts.append(
            f"The saved settings of this installation cannot be read and will be replaced ({damaged})"
        )
    if "credentials.json" in members:
        if passphrase:
            credentials = bundle.open_credentials(members, passphrase)
        else:
            notes.append(
                "Credentials in this backup are skipped until you enter the recovery passphrase"
            )
    elif config["credential_names"]:
        notes.append(
            "This backup has no credentials. Enter them again: "
            + ", ".join(config["credential_names"])
        )
    resume = _resumes(root, created_at)
    journal = read_json(root / JOURNAL, {}) or {}
    run = journal["run"] if resume else _stamp_of(_now())
    with app_settings.ignoring_saved(bool(damaged)):
        changes, _ = bundle.changes(root, members, credentials)
    replaced = [row for row in changes if row["action"] == "replace"]
    if replaced:
        conflicts.append(
            f"{len(replaced)} settings on this installation will be replaced"
        )
    result = dict(
        kind=kind,
        source=str(Path(source).expanduser()),
        created_at=created_at,
        app_version=config["app_version"],
        app_revision=config["app_revision"],
        this_version=bundle.app_version(),
        platform=config["platform"],
        credentials=config["credentials"],
        credential_names=config["credential_names"],
        settings=changes,
        resume=resume,
        run=run,
    )
    if kind == "full":
        if resume and not storage_dir:
            storage_dir = journal["locations"]["database"]
        with app_settings.ignoring_saved(bool(damaged)):
            result.update(
                _plan_full(
                    st,
                    Path(source).expanduser(),
                    members,
                    run,
                    resume,
                    storage_dir,
                    maps,
                    problems,
                    conflicts,
                    notes,
                )
            )
    if active := _active_runs(root):
        problems.append(
            f"Collection is running ({', '.join(active)}). Wait until it finishes or stop the scheduler"
        )
    return dict(result, problems=problems, conflicts=conflicts, notes=notes)


def _plan_full(
    st, source, members, run, resume, storage_dir, maps, problems, conflicts, notes
):
    root = Path(st.root)
    where = targets(st, storage_dir, maps, run)
    database = where["database"]
    # Only an interrupted restore continues with its databases. A finished one may have been used since.
    finished = resume and _has_databases_of(source, database)
    if not finished and database.exists() and any(database.iterdir()):
        problems.append(
            f"{database} is not empty. Choose a new directory for the databases"
        )
    if problem := layout_problem(st, database):
        problems.append(problem)
    for base in ("data", "reports"):
        if base in (maps or {}) and (problem := _link_problem(st, base, where[base])):
            problems.append(problem)
    if _has_databases(st) and not finished:
        conflicts.append(
            f"This installation will use the restored databases. The current ones stay in {st.settings.storage_dir}"
        )
    if (
        host_layout(CHECKOUT)
        and layout_problem(st, database) is None
        and not _same(database, st.settings.storage_dir)
    ):
        conflicts.append("The storage locations of this installation will be replaced")
    schema, pending, size = _database_problems(source)
    problems += schema
    if pending:
        notes.append(
            f"Databases that will be upgraded to this version: {', '.join(pending)}"
        )
    entries, generations = _plugin_targets(st, members, run)
    installed = plugins.registry(root)
    plugin_rows = []
    for key, entry in entries.items():
        issues = plugins.compatibility(entry)
        manifest = (entry.get("release") or {}).get("manifest", {})
        if key in installed:
            conflicts.append(
                f"Plugin {manifest.get('name', key)} and its data will be replaced by the backup"
            )
        plugin_rows.append(
            dict(
                id=key,
                name=manifest.get("name", key),
                version=manifest.get("version"),
                was_enabled=bool(entry.get("enabled")),
                problems=issues,
            )
        )
    components, missing, replaced = {}, 0, 0
    needs = {}
    if not finished:
        needs["database"] = (database, size)
    for row in full.rows(source):
        target = _destination(where, row, generations)
        total = components.setdefault(row["component"], dict(files=0, bytes=0))
        total["files"] += 1
        total["bytes"] += row["size"]
        blob = full.object_path(source.parent, row["object"])
        if not blob.is_file() or blob.stat().st_size != row["size"]:
            missing += 1
        if target.exists():
            if (
                target.stat().st_size == row["size"]
                and snapshot.sha256(target) == row["object"]
            ):
                continue
            replaced += 1
        path, amount = needs.get(
            row["base"], (where.get(row["base"], plugins.root_dir(root)), 0)
        )
        needs[row["base"]] = (path, amount + row["size"])
    if missing:
        problems.append(f"{missing} files of this backup are missing or incomplete")
    if replaced:
        conflicts.append(f"{replaced} existing files will be moved aside and replaced")
    value = full.manifest(source)
    notes += [
        f"Not in the backup: {row['base']} ({row['reason']})"
        for row in value["excluded"]
    ]
    if value["problems"]:
        notes.append(
            f"{len(value['problems'])} items could not be read when the backup was made"
        )
    space, short = _free_space(needs.values())
    problems += short
    runtime = json.loads(members["plugins.json"]).get("runtime")
    if plugin_runtime.needed(entries, runtime):
        notes.append(
            f"A Python {runtime.get('python', '')} environment with {len(runtime.get('packages', []))} packages will be created for plugins"
        )
    return dict(
        locations={k: str(v) for k, v in where.items() if k != "config"},
        original_locations=json.loads(members["storage.json"])["bases"],
        components=components,
        plugins=plugin_rows,
        space=space,
    )


def _active_runs(root):
    state = read_json(Path(root) / "state/scheduler.json", {}) or {}
    running = []
    for lane, run in (state.get("active") or {}).items():
        try:
            os.kill(int(run["pid"]), 0)
            running.append(lane)
        except (KeyError, TypeError, ValueError, ProcessLookupError):
            continue
        except PermissionError:
            running.append(lane)
    return running


def _resumes(root, created_at):
    journal = read_json(Path(root) / JOURNAL, {}) or {}
    return (
        journal.get("stamp") == _stamp_of(created_at) and journal.get("stage") != "done"
    )


def _has_databases_of(source, database):
    """The marker is written with the verified databases, in one step (backend/storage/backup.py)."""
    marker = read_json(Path(database) / storage_config.MARKER, {}) or {}
    made = json.loads((Path(source) / storage_backup.MANIFEST).read_text())[
        "created_at"
    ]
    return marker.get("backup_created_at") == made


def hold(root, reason):
    atomic_write_json(
        dict(since=_now(), reason=reason), Path(root) / data_providers.HOLD
    )


class _Aside:
    """Keeps every file a restore replaces."""

    def __init__(self, root, directory):
        self.root, self.directory = Path(root), Path(directory)

    def _target(self, path):
        path = Path(os.path.abspath(path))
        inside = (
            path.relative_to(self.root)
            if path.is_relative_to(self.root)
            else Path("other", *path.parts[1:])
        )
        target = self.directory / inside
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def copy(self, path):
        if Path(path).exists() and not self._target(path).exists():
            shutil.copy2(path, self._target(path))

    def move(self, path):
        for item in (
            Path(path),
            Path(f"{path}-wal"),
            Path(f"{path}-shm"),
            Path(f"{path}.wal"),
        ):
            if item.exists():
                shutil.move(item, self._target(item))


def _set_damaged_aside(root, aside):
    """Unreadable settings, or settings whose key is lost, cannot be merged. They are kept with the replaced files."""
    try:
        sealed.load_key(root)
    except sealed.SealError:
        if sealed.key_path(root).exists():
            aside.move(sealed.key_path(root))
    if app_settings.damage(root):
        aside.move(root / app_settings.SETTINGS)
        if not sealed.key_path(root).exists():
            aside.move(root / sealed.ENVELOPE)
    try:
        data_providers.overrides(root)
    except ValueError:
        aside.move(root / data_providers.SETTINGS)


def _put(blob, row, target, aside):
    """Copy one object to its place, verified; returns False when it was already there."""
    if target.exists():
        if (
            target.stat().st_size == row["size"]
            and snapshot.sha256(target) == row["object"]
        ):
            return False
        aside.move(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.restoring")
    try:
        shutil.copyfile(blob, temporary)
        if snapshot.sha256(temporary) != row["object"]:
            raise PortabilityError(
                f"{row['base']}:{row['path']} is damaged in the backup"
            )
        os.chmod(temporary, row.get("mode", 0o600))
        stamp = (row.get("stamp") or [None])[0]
        if stamp:
            os.utime(temporary, ns=(stamp[1], stamp[1]))
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _link(root, base, path):
    current = Path(root) / base
    path.mkdir(parents=True, exist_ok=True)
    if current.is_symlink():
        return
    if current.exists():
        current.rmdir()  # checked empty by the plan
    current.symlink_to(path, target_is_directory=True)


def write_layout(st, values, aside):
    """Record storage locations for this installation."""
    path = layout_file(CHECKOUT)
    aside.copy(path)
    current = host_layout(CHECKOUT)
    value = {**current, "root": str(CHECKOUT), **values}
    if not values.get("database_paths"):
        value.pop("database_paths", None)
    atomic_write_json(value, path)
    storage.release_all()
    storage.reset_cache()


def run(
    st,
    source,
    *,
    passphrase=None,
    storage_dir=None,
    maps=None,
    replace=False,
    progress=lambda **_: None,
):
    """Restore ``source``. Raises before changing anything when the plan has problems or unconfirmed conflicts."""
    with state_lock("portability_backup", blocking=False, root=st.root) as free:
        if not free:
            raise PortabilityError("A backup or restore is running")
        progress(stage="Checking the backup")
        preview = plan(
            st, source, passphrase=passphrase, storage_dir=storage_dir, maps=maps
        )
        if preview["problems"]:
            raise PortabilityError("; ".join(preview["problems"]))
        if preview["conflicts"] and not replace and not preview["resume"]:
            raise PortabilityError(
                "Confirm replacing existing data: " + "; ".join(preview["conflicts"])
            )
        return _run(
            st, Path(source).expanduser(), preview, passphrase, maps or {}, progress
        )


def _run(st, source, preview, passphrase, maps, progress):
    root = Path(st.root)
    kind, created_at, members, _ = open_backup(source)
    credentials = (
        bundle.open_credentials(members, passphrase)
        if passphrase and "credentials.json" in members
        else None
    )
    previous = read_json(root / JOURNAL, {}) or {}
    started = _now()
    journal = dict(
        source=str(source),
        kind=kind,
        stamp=_stamp_of(created_at),
        run=preview["run"],
        stage="started",
        started_at=started,
        locations=preview.get("locations"),
        plugins=[p["id"] for p in preview.get("plugins", []) if p["was_enabled"]],
        aside=previous["aside"]
        if preview["resume"]
        else f"state/portability/pre-restore-{_stamp_of(started)}",
    )

    def stage(name):
        journal["stage"] = name
        atomic_write_json(journal, root / JOURNAL)
        progress(stage=name)

    hold(root, f"Restored from {source.name}")
    aside = _Aside(root, root / journal["aside"])
    stage("Preparing")
    _set_damaged_aside(root, aside)
    if credentials:
        bundle.adopt_key(root, credentials)  # before anything else needs a key
    copied = 0
    if kind == "full":
        where = {k: Path(v) for k, v in preview["locations"].items()}
        database = where["database"]
        for base in ("data", "reports"):
            if base in maps:
                _link(root, base, where[base])
        if not (preview["resume"] and _has_databases_of(source, database)):
            stage("Databases")
            database.parent.mkdir(parents=True, exist_ok=True)
            storage.release_all()
            storage_backup.restore(st, source, database)
        entries, generations = _plugin_targets(st, members, preview["run"])
        stage("Files")
        for count, row in enumerate(full.rows(source), 1):
            blob = full.object_path(source.parent, row["object"])
            copied += _put(blob, row, _destination(where, row, generations), aside)
            progress(files=count)
        stage("Plugins")
        plugins.pending(
            root,
            {
                key: (
                    entry,
                    (credentials or {}).get("plugins", {}).get(key),
                    f"restored-{preview['run']}",
                )
                for key, entry in entries.items()
            },
        )
        # The package list outlives a failure of the download below.
        runtime = plugin_runtime.of_backup(members)
        if plugin_runtime.needed(entries, runtime):
            plugin_runtime.remember(root, runtime)
    stage("Settings")
    bundle.apply(root, members, credentials, keep=aside.copy)
    if kind == "full":
        stage("Storage locations")
        values = {}
        if not _same(where["database"], st.settings.storage_dir):
            values = {"storage_dir": str(where["database"]), "database_paths": {}}
            if st.settings.archive_dir:
                values["archive_dir"] = str(where["archive"])
        if "archive" in maps:
            values["archive_dir"] = str(where["archive"])
        if values:
            write_layout(st, values, aside)
        stage("Upgrading databases")
        # The backup is the copy from before the migration.
        restored = storage.for_root(root)
        existing_files = [n for n, db in restored.databases.items() if db.path.exists()]
        storage_backup.protected_migrate(restored, existing_files, skip_backup=True)
        if plugin_runtime.pending(root):
            stage("Plugin Python environment")
            try:
                plugin_runtime.complete(root)
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                pass  # reported by validate(); the data is restored and this step can be repeated
    stage("done")
    return dict(
        kind=kind,
        files_copied=copied,
        replaced_files=str(aside.directory) if aside.directory.exists() else None,
        locations=preview.get("locations"),
        validation=validate(storage.for_root(root)),
        next_step="Restart Research, check the result and resume collection",
    )


def validate(st):
    """Checks required before collection may resume."""
    root = Path(st.root)
    journal = read_json(root / JOURNAL, {}) or {}
    problems, databases = [], {}
    if journal and journal.get("stage") != "done":
        problems.append(
            f"The restore stopped at “{journal.get('stage')}”. Run it again to finish"
        )
    for base in ("data", "reports"):
        path = root / base
        if path.is_symlink() and not path.is_dir():
            problems.append(f"{base}: {os.path.realpath(path)} is not available")
    try:
        app_settings.saved_values(root)
        data_providers.overrides(root)
    except ValueError as error:
        problems.append(str(error))
    for name, db in st.databases.items():
        if not db.path.exists():
            databases[name] = "not created yet"
            # The default directory is created on first use. A configured one must be there.
            folder = db.path.parent
            if folder in st.settings.managed_dirs and not folder.is_dir():
                problems.append(
                    f"Database folder {folder} is not available. Connect the disk"
                )
            continue
        try:
            pending = db.pending_steps()
            databases[name] = "upgrade required" if pending else "ok"
            if pending:
                problems.append(f"{name}: run python -m backend.storage migrate")
        except (SchemaError, storage.StorageError, OSError, RuntimeError) as error:
            databases[name] = "unusable"
            problems.append(f"{name}: {error}")
    problems = list(dict.fromkeys(problems))
    notes = []
    if plugin_runtime.pending(root):
        notes.append(
            "Python plugins cannot start yet: run python -m backend.portability plugin-python"
        )
    return dict(
        ok=not problems,
        problems=problems,
        notes=notes,
        databases=databases,
        plugins_to_enable=journal.get("plugins", []),
    )


def release(st):
    """Validate, then let the scheduler and providers work again."""
    result = validate(st)
    if not result["ok"]:
        raise PortabilityError("Collection stays off: " + "; ".join(result["problems"]))
    (Path(st.root) / data_providers.HOLD).unlink(missing_ok=True)
    return result
