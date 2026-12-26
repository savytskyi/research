"""Resolve local files named by a Depth Archive."""

from contextlib import contextmanager
import os
from pathlib import Path
import stat


class CatalogError(RuntimeError):
    """The producer's catalog or a referenced artifact is invalid."""


def archive_path(root, reference):
    """Resolve an archive-relative reference, including symlinks, under its canonical root."""
    if not isinstance(reference, str) or not reference or "\0" in reference:
        raise CatalogError("Invalid Depth Archive artifact reference")
    relative = Path(reference)
    if relative.is_absolute() or ".." in relative.parts:
        raise CatalogError(
            f"Depth Archive artifact must be relative to DATA_ROOT: {reference!r}"
        )
    try:
        root = Path(root).resolve()
        path = (root / relative).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise CatalogError(
            f"Cannot resolve Depth Archive artifact: {reference!r}"
        ) from exc
    if path == root or not path.is_relative_to(root):
        raise CatalogError(
            f"Depth Archive artifact is outside DATA_ROOT: {reference!r}"
        )
    return path


def archive_file(root, reference):
    path = archive_path(root, reference)
    if not stat.S_ISREG(path.stat().st_mode):
        raise CatalogError(
            f"Depth Archive artifact is not a regular file: {reference!r}"
        )
    return path


@contextmanager
def open_archive_file(path):
    """Open a resolved file without following a symlink introduced after resolution."""
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for directory in path.parts[1:-1]:
            child = os.open(
                directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = child
        file_fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
        )
    finally:
        os.close(fd)
    with os.fdopen(file_fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise CatalogError("Depth Archive artifact is not a regular file")
        yield stream
