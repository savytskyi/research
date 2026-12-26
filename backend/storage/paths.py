"""Resolve a data file path to (Storage, dataset id) when that path is a managed tabular dataset.

The application root of a path is the directory above its ``data/`` segment, so a test that writes
``<tmp>/data/clean/eia/x.csv`` uses ``<tmp>``'s own disposable databases and can never touch production files.
"""

import os
from pathlib import PurePosixPath

from backend.common.paths import ROOT

from . import datasets
from .engine import for_root


def _linked_data_root(absolute):
    """(root, rel) when ``absolute`` lies in the real directory this checkout's ``data`` symlink points to.

    Production's ``data`` is a symlink to the external volume (deploy/README.md); a path a caller resolved
    (``Path.resolve()``) then has no ``<root>/data`` prefix and would otherwise be attributed to the volume's
    parent directory as if it were another application root, with its own (empty) databases.
    """
    link = os.path.join(str(ROOT), "data")
    if not os.path.islink(link):
        return None
    target = os.path.realpath(link)
    text = str(absolute)
    if text == target or text.startswith(target.rstrip("/") + "/"):
        return str(ROOT), PurePosixPath(
            "data", os.path.relpath(text, target)
        ).as_posix()
    return None


def _root_and_rel(path):
    absolute = PurePosixPath(os.path.abspath(os.fspath(path)))
    linked = _linked_data_root(absolute)
    if linked is not None:
        return linked
    parts = absolute.parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i] == "data":
            return str(PurePosixPath(*parts[:i])), PurePosixPath(*parts[i:]).as_posix()
    return None, None


def locate(path):
    """(storage, datasets.Ref) for a managed CSV dataset path, else None."""
    if not isinstance(path, (str, os.PathLike)) or not os.fspath(path).lower().endswith(
        ".csv"
    ):
        return None
    root, rel = _root_and_rel(path)
    if root is None:
        return None
    st = for_root(root)
    ref = datasets.ref_for_path(st, rel)
    return (st, ref) if ref else None
