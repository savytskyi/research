"""What this installation stores, where, and what losing it means."""

from fnmatch import fnmatchcase
from functools import lru_cache
import json
import os
from pathlib import Path
import shutil

from backend.common.paths import CHECKOUT
from backend.storage import deployment

from . import plugins

IGNORED_NAMES = {".DS_Store", "__pycache__", ".snapshots", ".oil-storage"}


@lru_cache(maxsize=1)
def catalog():
    return json.loads((CHECKOUT / "config/storage_inventory.json").read_text())


def flow_dir(storage_dir, archive_dir):
    """Where backend/markets/crypto/flow_storage.py keeps trades and order books."""
    return (archive_dir / "db" if archive_dir else storage_dir) / "crypto-flow"


def unused_flow(st):
    """Order book directories beside a database that was moved on its own."""
    current = os.path.realpath(bases(st)["flow"])
    folders = {
        os.path.realpath(db.path.parent / "crypto-flow") for db in st.databases.values()
    }
    return sorted(f for f in folders if f != current and _has_files(f))


def _has_files(folder):
    return any(files for _, _, files in os.walk(folder))


def bases(st):
    """Directory of every logical base of this installation."""
    root = Path(st.root)
    return {
        "state": root / "state",
        "data": root / "data",
        "reports": root / "reports",
        "config": root / "config",
        "database": st.settings.storage_dir,
        "flow": flow_dir(st.settings.storage_dir, st.settings.archive_dir),
        "archive": st.settings.archive_root,
    }


@lru_cache(maxsize=1)
def _patterns():
    rows = [
        (*path.split(":", 1), component)
        for component in catalog()["components"]
        for path in component["paths"]
    ]
    return sorted(rows, key=lambda row: len(row[1]), reverse=True)


def classify(base, relative):
    """Inventory row of a file: the longest pattern matching it or one of its parent directories."""
    parts = Path(relative).parts
    prefixes = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
    for row_base, pattern, component in _patterns():
        if row_base == base and any(
            fnmatchcase(prefix, pattern) for prefix in prefixes
        ):
            return component
    return None


def selected(base):
    """Top-level names to visit in shared directories; None visits the whole base."""
    if base in ("archive", "config"):
        return [
            pattern
            for component in catalog()["components"]
            for row_base, pattern in (path.split(":", 1) for path in component["paths"])
            if row_base == base
        ]
    return None


def walk(
    st, kinds, only=None, *, found_link=lambda *_: None, failed=lambda message: None
):
    """Yield (component, base, relative path, DirEntry-like Path) for regular files of ``kinds``.

    Excluded directories are pruned without reading them. A link to a place inside the same base is read as a
    copy. ``found_link(base, relative, path)`` receives every other link that could hold wanted files, and ``failed(message)`` every directory that could not be read."""
    for base, top in bases(st).items():
        if only and base not in only:
            continue
        if base == "database":
            continue  # databases have their own snapshots
        if base in ("archive", "config"):
            starts = [
                p for pattern in selected(base) for p in sorted(top.glob(pattern))
            ]
        else:
            starts = [top]
        for start in starts:
            if start.is_file():
                component = classify(base, start.relative_to(top).as_posix())
                if component and component["kind"] in kinds:
                    yield component, base, start.relative_to(top).as_posix(), start
                continue
            for directory, names, files in os.walk(
                os.path.realpath(start), onerror=lambda e: _unreadable(e, failed)
            ):
                inside = Path(directory).relative_to(os.path.realpath(top))
                for name in names:
                    path, relative = Path(directory, name), (inside / name).as_posix()
                    if not path.is_symlink() or not _wanted(base, relative, kinds):
                        continue
                    if _inside(path, top):
                        yield from _linked(
                            base, relative, path, kinds, found_link, failed
                        )
                    else:
                        found_link(base, relative, path)
                names[:] = sorted(
                    n
                    for n in names
                    if n not in IGNORED_NAMES
                    and _wanted(base, (inside / n).as_posix(), kinds)
                    and not os.path.islink(os.path.join(directory, n))
                )
                for name in sorted(files):
                    path = Path(directory, name)
                    if name in IGNORED_NAMES or name.startswith("._"):
                        continue
                    relative = (inside / name).as_posix()
                    component = classify(base, relative)
                    if component is None or component["kind"] not in kinds:
                        continue
                    if path.is_symlink() and not _inside(path, top):
                        found_link(base, relative, path)
                    else:
                        yield component, base, relative, path


def _inside(link, top):
    """Whether a link leads to another place in ``top``, and not to a folder that contains the link."""
    real = Path(os.path.realpath(link))
    parent = Path(os.path.realpath(link.parent))
    return (
        real.is_relative_to(os.path.realpath(top))
        and real.exists()
        and not parent.is_relative_to(real)
    )


def _linked(base, relative, link, kinds, found_link, failed):
    """Files of a linked folder under the name of the link. Links below it are only reported."""
    for directory, names, files in os.walk(
        link, onerror=lambda e: _unreadable(e, failed)
    ):
        inside = Path(relative, Path(directory).relative_to(link))
        for name in sorted(names + files):
            path, row = Path(directory, name), (inside / name).as_posix()
            component = classify(base, row)
            if (
                name in IGNORED_NAMES
                or name.startswith("._")
                or component is None
                or component["kind"] not in kinds
            ):
                continue
            if path.is_symlink():
                found_link(base, row, path)
            elif path.is_file():
                yield component, base, row, path


def _unreadable(error, failed):
    if not isinstance(error, FileNotFoundError):
        failed(f"{error.filename}: {error.strerror}")


def _wanted(base, relative, kinds):
    component = classify(base, relative)
    if component is None or component["kind"] in kinds:
        return True
    # A nested pattern can still select files below an excluded directory.
    return any(
        b == base and p.startswith(relative + "/") and c["kind"] in kinds
        for b, p, c in _patterns()
    )


def device(path):
    path = Path(os.path.realpath(path))
    while not path.exists() and path != path.parent:
        path = path.parent
    return os.stat(path).st_dev


def _location(path):
    try:
        available = Path(path).is_dir()
        free = shutil.disk_usage(path).free if available else None
    except OSError:
        available, free = False, None
    return dict(path=os.path.realpath(path), available=available, free_bytes=free)


def report(st, *, sizes=False):
    """Machine-readable inventory for the dashboard and ``python -m backend.portability inventory``."""
    system = deployment.internal_device()
    locations = {}
    for base, path in bases(st).items():
        locations[base] = dict(_location(path), system_disk=device(path) == system)
    databases = [
        dict(
            id=f"database:{name}",
            name=name,
            owner=st.settings.databases[name].description or "Storage",
            kind="authoritative",
            system_disk=device(row["path"]) == system,
            loss="Collected history and publication-time evidence.",
            backup="Consistent snapshot in every full backup",
            **row,
        )
        for name, row in deployment.locations(st)["databases"].items()
    ]
    totals = {}
    if sizes:
        for component, base, _, path in walk(
            st, ("authoritative", "derived", "configuration", "secret")
        ):
            row = totals.setdefault(component["id"], [0, 0])
            try:
                row[0] += path.stat().st_size
            except FileNotFoundError:
                continue
            row[1] += 1
    components = [
        dict(
            id=c["id"],
            name=c["name"],
            owner=c["owner"],
            kind=c["kind"],
            loss=c["loss"],
            paths=c["paths"],
            backup={
                "authoritative": "Full backup",
                "configuration": "Configuration and full backup",
                "secret": "Encrypted, with a recovery passphrase",
            }.get(c["kind"], "Not backed up"),
            bytes=totals.get(c["id"], [None])[0] if sizes else None,
            files=totals.get(c["id"], [0, 0])[1] if sizes else None,
        )
        for c in catalog()["components"]
    ]
    return dict(
        version=1,
        root=str(st.root),
        locations=locations,
        databases=databases,
        components=components,
        plugins=plugins.inventory(st.root),
    )
