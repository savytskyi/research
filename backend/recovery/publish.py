"""Rollback for publications that replace several files: restore every file if any step fails."""

import os
from pathlib import Path


class FileTransaction:
    """Snapshot ``paths`` on entry; on an exception put each back exactly (or remove it if it did not exist).

    Content-addressed evidence written meanwhile (raw files, normalized records, prepared pages) is
    immutable and unreferenced after a rollback, so it is left in place as provenance.
    """

    def __init__(self, paths):
        self.paths = [Path(p) for p in paths]
        self.saved = {}

    def __enter__(self):
        self.saved = {
            path: path.read_bytes() if path.exists() else None for path in self.paths
        }
        return self

    def __exit__(self, kind, error, tb):
        if kind is None:
            return False
        for path, content in self.saved.items():
            if content is None:
                path.unlink(missing_ok=True)
                continue
            if path.exists() and path.read_bytes() == content:
                continue
            tmp = path.with_name(path.name + ".rollback")
            tmp.write_bytes(content)
            os.replace(tmp, path)
        return False
