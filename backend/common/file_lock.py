"""Exclusive advisory locks on files, for state that several processes update."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path

from backend.common.paths import ROOT

LOCK_BUSY = 75  # EX_TEMPFAIL


@contextmanager
def try_lock(path, *, blocking=True, lease=False):
    """Hold an exclusive ``flock`` on ``path``; yields ``False`` if non-blocking and already held.

    With ``lease``, jobs started by process_group.py hold it too: it is free once this process and all of them have
    closed it. An explicit unlock would take it from a job that still runs."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        os.set_inheritable(handle.fileno(), lease)
        try:
            yield True
        finally:
            if not lease:
                fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def exclusive(path):
    """Hold an exclusive ``flock`` on ``path`` (created if missing) for the block, waiting for any other holder."""
    with try_lock(path, blocking=True):
        yield


def lock_held_elsewhere(path):
    """True while any process holds the lock file, shared or exclusively. Never creates the file."""
    if not Path(path).exists():
        return False
    with try_lock(path, blocking=False) as free:
        return not free


def state_lock_dir(root=None):
    """Directory holding state advisory locks (honours SR_SYNC_STATUS_PATH in tests)."""
    status_path = os.environ.get("SR_SYNC_STATUS_PATH")
    if status_path:
        return Path(status_path).parent
    return Path(ROOT if root is None else root) / "state"


def state_lock(name, *, blocking=True, root=None, lease=False):
    """Advisory lock in the state directory; yields ``False`` if non-blocking and held."""
    return try_lock(
        state_lock_dir(root) / f"{name}.lock", blocking=blocking, lease=lease
    )


def locked(root, name):
    """``state/<name>.lock`` under ``root``: one writer at a time for the files of a source or job."""
    return exclusive(Path(root) / "state" / f"{name}.lock")
