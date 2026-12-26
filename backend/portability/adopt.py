"""Use storage that already exists, for example an external disk moved from another computer.

``discover`` looks for Research storage below a directory. ``run`` connects it: databases, collected data, reports,
archives and plugins are used where they are and are not copied. Only ``state/`` (settings and checkpoints, small) is copied
into this installation, because it belongs to the installation and not to the disk."""

from datetime import datetime
import fnmatch
import json
import os
from pathlib import Path

import backend.storage as storage
from backend.common import app_settings
from backend.common.file_lock import state_lock
from backend.storage import config as storage_config
from backend.storage import migrations
from backend.storage.engine import connect_duckdb

from . import PortabilityError, full, inventory, plugins, restore, snapshot

PARTS = ("databases", "data", "reports", "state", "plugins", "archive")
DEPTH = 4
DATA_FOLDERS = ("raw", "clean", "derived")
OLD_COPY_SECONDS = 3 * 86400


def _layout():
    return storage_config.load_layout(storage_config.DEFAULT_LAYOUT)["databases"]


def _names(path):
    try:
        with os.scandir(path) as entries:
            return {e.name: e.is_dir() for e in entries}
    except OSError:
        return {}


def discover(path):
    """Candidates for every part: {part: [paths]}, looking at most DEPTH folders deep."""
    start = Path(path).expanduser()
    if not start.is_dir():
        raise PortabilityError(
            f"{start} is not available. Connect the disk and try again"
        )
    files = {
        spec.get("file", f"{n}.{spec.get('engine', 'duckdb')}")
        for n, spec in _layout().items()
    }
    archive_folders = inventory.selected("archive")
    found = {part: [] for part in (*PARTS, "backups")}
    queue = [(start, 0)]
    while queue:
        folder, depth = queue.pop(0)
        names = _names(folder)
        directories = {n for n, is_dir in names.items() if is_dir}
        if full.PART in directories and "MANIFEST.json" in names:
            found["backups"].append(str(folder))
            continue
        if "MANIFEST.json" in names and files & names.keys():
            continue  # a database-only backup is not live storage
        if (storage_config.MARKER in names and files & names.keys()) or len(
            files & names.keys()
        ) > 2:
            found["databases"].append(str(folder))
            continue
        if any(fnmatch.filter(directories, n) for n in archive_folders):
            found["archive"].append(str(folder))  # databases and data may be inside
        if folder.name == "data" and any(n in directories for n in DATA_FOLDERS):
            found["data"].append(str(folder))
            if "db" in directories:
                queue.append((folder / "db", depth + 1))
            continue
        if folder.name == "reports" and names:
            found["reports"].append(str(folder))
            continue
        if folder.name == "state" and names.keys() & {
            "app_settings.json",
            "scheduler.json",
            "data_provider_settings.json",
        }:
            found["state"].append(str(folder))
            continue
        if "registry.json" in names and "releases" in directories:
            found["plugins"].append(str(folder))
            continue
        if depth < DEPTH:
            queue += [
                (folder / n, depth + 1)
                for n in sorted(directories)
                if not n.startswith(".") and n != "node_modules"
            ]
    return found


def _database(path, name, engine):
    """State of one existing database file, opened read-only."""
    steps = migrations.steps_for(name, engine)
    try:
        if engine == "sqlite":
            import sqlite3

            con = sqlite3.connect(
                f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=5
            )
            try:
                check = [r[0] for r in con.execute("PRAGMA quick_check")]
                done = migrations.applied(con)
            finally:
                con.close()
            if check != ["ok"]:
                return ["integrity check failed"], []
        else:
            # Opening read-only replays an existing WAL in memory and leaves the files unchanged.
            con = connect_duckdb(path, read_only=True)
            try:
                done = migrations.applied(con)
            finally:
                con.close()
    except Exception as error:
        if "lock" in str(error).lower():
            return ["is in use by another installation. Stop it first"], []
        return [f"cannot be opened ({type(error).__name__})"], []
    return migrations.check(steps, done), migrations.pending(steps, done)


def _old_copies(folder, names):
    """{database: last written date} of those much older than the newest database beside them.

    A database that was moved to another disk can leave its old file behind."""
    written = {}
    for name in names:
        spec = _layout()[name]
        file = folder / spec.get("file", f"{name}.{spec.get('engine', 'duckdb')}")
        written[name] = max(
            p.stat().st_mtime for p in (file, Path(f"{file}.wal")) if p.exists()
        )
    newest = max(written.values(), default=0)
    return {
        name: datetime.fromtimestamp(value).date().isoformat()
        for name, value in sorted(written.items())
        if newest - value > OLD_COPY_SECONDS
    }


def plan(st, path, choices=None):
    """What would be connected. ``choices`` selects one directory where several were found, or ``none`` to leave a part out."""
    choices = {k: v for k, v in (choices or {}).items() if v}
    skipped = {k for k, v in choices.items() if v == "none"}
    choices = {k: str(Path(v).expanduser()) for k, v in choices.items()}
    if unknown := set(choices) - set(PARTS):
        raise PortabilityError(f"Unknown part: {', '.join(sorted(unknown))}")
    found = discover(path)
    problems, conflicts, notes, selected = [], [], [], {}
    for part in PARTS:
        candidates = found.get(part, [])
        if part in skipped:
            continue
        if part in choices:
            if not Path(choices[part]).is_dir():
                problems.append(f"{part}: {choices[part]} is not available")
            selected[part] = choices[part]
        elif len(candidates) == 1:
            selected[part] = candidates[0]
        elif candidates:
            problems.append(
                f"Several {part} folders were found. Choose one: {', '.join(candidates)}"
            )
    if not selected and not problems:
        problems.append("No Research storage was found here")
    databases = {}
    if "databases" in selected:
        folder = Path(selected["databases"])
        for name, spec in _layout().items():
            engine = spec.get("engine", "duckdb")
            file = folder / spec.get("file", f"{name}.{engine}")
            if not file.is_file():
                databases[name] = dict(status="missing")
                continue
            issues, pending = _database(file, name, engine)
            databases[name] = dict(
                status="unusable" if issues else "upgrade" if pending else "ok",
                bytes=file.stat().st_size,
            )
            problems += [f"Database {name} {issue}" for issue in issues]
        missing = sorted(
            n for n, row in databases.items() if row["status"] == "missing"
        )
        if missing:
            notes.append(
                f"Not on this storage; new empty databases will be created: {', '.join(missing)}"
            )
        if old := _old_copies(folder, databases.keys() - set(missing)):
            conflicts.append(
                "These databases were last written much earlier than the others and may be old copies: "
                + ", ".join(f"{name} ({date})" for name, date in old.items())
                + ". If a newer full backup exists, restore it instead"
            )
        if problem := restore.layout_problem(st, folder):
            problems.append(problem)
        if restore._has_databases(st) and not restore._same(
            folder, st.settings.storage_dir
        ):
            conflicts.append(
                f"The current databases in {st.settings.storage_dir} will no longer be used. They are not deleted"
            )
    for base in ("data", "reports"):
        if base in selected and (
            problem := restore._link_problem(st, base, Path(selected[base]))
        ):
            problems.append(problem)
    replaced = 0
    if "state" in selected and os.path.realpath(selected["state"]) != os.path.realpath(
        st.root / "state"
    ):
        for relative, source in _state_files(selected["state"]):
            target = Path(st.root) / "state" / relative
            if target.exists() and (
                snapshot.engine(source) or target.read_bytes() != source.read_bytes()
            ):
                replaced += 1
        if replaced:
            conflicts.append(
                f"{replaced} settings and checkpoint files will be replaced; the current ones are kept"
            )
    elif "state" not in selected:
        notes.append(
            "No settings or checkpoints were found. Restore a configuration backup as well, or collectors start new backfills"
        )
    plugin_rows = []
    if "plugins" in selected:
        registry = json.loads((Path(selected["plugins"]) / "registry.json").read_text())
        plugin_rows = [
            dict(
                id=k,
                version=(e.get("release") or {}).get("manifest", {}).get("version"),
                was_enabled=bool(e.get("enabled")),
                problems=plugins.compatibility(e),
            )
            for k, e in registry.items()
        ]
        if plugins.registry(st.root) and os.path.realpath(
            selected["plugins"]
        ) != os.path.realpath(plugins.root_dir(st.root)):
            conflicts.append(
                "The plugins of this installation will no longer be used. They are not deleted"
            )
    if active := restore._active_runs(st.root):
        problems.append(
            f"Collection is running ({', '.join(active)}). Wait until it finishes or stop the scheduler"
        )
    return dict(
        found=found,
        selected=selected,
        databases=databases,
        plugins=plugin_rows,
        problems=problems,
        conflicts=conflicts,
        notes=notes,
    )


def _state_files(directory):
    directory = Path(directory)
    for folder, names, files in os.walk(directory):
        inside = Path(folder).relative_to(directory)
        names[:] = [
            n
            for n in names
            if not (Path(folder) / n).is_symlink()
            and inventory._wanted(
                "state",
                (inside / n).as_posix(),
                ("authoritative", "configuration", "secret"),
            )
        ]
        for name in files:
            path, relative = Path(folder, name), (inside / name).as_posix()
            component = inventory.classify("state", relative)
            if (
                component
                and component["kind"] in ("authoritative", "configuration", "secret")
                and not path.is_symlink()
                and not snapshot.is_sidecar(path)
            ):
                yield relative, path


def _disable_plugins(directory, aside):
    path = Path(directory) / "registry.json"
    registry = json.loads(path.read_text())
    if any(entry.get("enabled") for entry in registry.values()):
        aside.copy(path)
        for entry in registry.values():
            entry["enabled"] = False
        restore.atomic_write_json(registry, path)


def run(st, path, choices=None, *, replace=False, progress=lambda **_: None):
    with state_lock("portability_backup", blocking=False, root=st.root) as free:
        if not free:
            raise PortabilityError("A backup or restore is running")
        progress(stage="Checking the storage")
        preview = plan(st, path, choices)
        if preview["problems"]:
            raise PortabilityError("; ".join(preview["problems"]))
        if preview["conflicts"] and not replace:
            raise PortabilityError(
                "Confirm the change: " + "; ".join(preview["conflicts"])
            )
        return _run(st, path, preview, progress)


def _run(st, path, preview, progress):
    root, selected = Path(st.root), preview["selected"]
    stamp = restore._stamp_of(restore._now())
    aside = restore._Aside(root, root / f"state/portability/pre-restore-{stamp}")
    restore.hold(root, f"Storage connected from {path}")
    journal = dict(
        source=str(path),
        kind="adopt",
        stamp=stamp,
        stage="Settings and checkpoints",
        locations=selected,
        plugins=[p["id"] for p in preview["plugins"] if p["was_enabled"]],
        aside=str(aside.directory.relative_to(root)),
    )

    def stage(name):
        journal["stage"] = name
        restore.atomic_write_json(journal, root / restore.JOURNAL)
        progress(stage=name)

    stage("Settings and checkpoints")
    if "state" in selected and os.path.realpath(selected["state"]) != os.path.realpath(
        root / "state"
    ):
        for relative, source in _state_files(selected["state"]):
            target = root / "state" / relative
            aside.move(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.restoring")
            temporary.unlink(missing_ok=True)
            snapshot.copy(source, temporary)
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
    stage("Storage locations")
    for base in ("data", "reports"):
        if base in selected:
            restore._link(root, base, Path(selected[base]))
    values = {}
    if "databases" in selected:
        folder = Path(selected["databases"])
        marker = folder / storage_config.MARKER
        if not marker.exists():
            marker.write_text(json.dumps({"adopted_at": restore._now()}))
        if not restore._same(folder, st.settings.storage_dir):
            values = {"storage_dir": str(folder), "database_paths": {}}
    # Archives are often on another disk than the databases, so they are connected on their own as well.
    if "archive" in selected and not (
        st.settings.archive_dir
        and restore._same(Path(selected["archive"]), st.settings.archive_dir)
    ):
        values["archive_dir"] = selected["archive"]
    if values:
        restore.write_layout(st, values, aside)
    if "plugins" in selected and os.path.realpath(
        selected["plugins"]
    ) != os.path.realpath(plugins.root_dir(root)):
        _disable_plugins(selected["plugins"], aside)
        app_settings.save("SR_PLUGIN_ROOT", os.path.realpath(selected["plugins"]), root)
    connected = storage.for_root(root)
    if any(row["status"] == "upgrade" for row in preview["databases"].values()):
        journal["upgrade"] = (
            True  # validate() asks for the explicit migration, which makes its own backup first
        )
    stage("done")
    return dict(
        kind="adopt",
        connected=selected,
        validation=restore.validate(connected),
        next_step="Restart Research, check the result and resume collection",
    )
