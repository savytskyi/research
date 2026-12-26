"""Host storage settings: where this installation keeps its databases.

Kept in local Git metadata, which linked worktrees share for isolation, or in ``state/storage_layout.json`` of the main
checkout (installations without Git, restored and adopted installations)."""

import json
from pathlib import Path

LAYOUT = "state/storage_layout.json"
GIT_NAMES = ("storage-layout.json", "oil-storage.json")


def _git_dir(checkout):
    git_dir = Path(checkout) / ".git"
    if git_dir.is_file():
        pointer = git_dir.read_text().strip()
        if not pointer.startswith("gitdir: "):
            return None
        git_dir = (git_dir.parent / pointer.removeprefix("gitdir: ")).resolve()
        common = git_dir / "commondir"
        if common.is_file():
            git_dir = (git_dir / common.read_text().strip()).resolve()
    return git_dir


def layout_file(checkout):
    """The file that defines the host layout, or the one to create when there is none."""
    git_dir = _git_dir(checkout)
    for name in GIT_NAMES if git_dir else ():
        if (git_dir / name).is_file():
            return git_dir / name
    main = git_dir.parent if git_dir and git_dir.is_dir() else Path(checkout)
    return main / LAYOUT


def host_layout(checkout):
    path = layout_file(checkout)
    try:
        layout = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    if path.name == Path(LAYOUT).name:
        # state/ moves between machines and containers, so this file belongs to the checkout that holds it.
        layout["root"] = str(path.parent.parent.resolve())
    return layout
