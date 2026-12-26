"""Validate independently committed activity snapshots, including retained history."""

from pathlib import Path
import hashlib
import json
import stat
from backend.collectors.aviation.activity import load
from backend.common.common import ROOT


def validate_snapshot(root, key, item):
    path = Path(root) / f"data/clean/aviation/activity/{key}.json"
    if getattr(path.stat(), "st_flags", 0) & getattr(stat, "SF_DATALESS", 0x40000000):
        raise OSError(
            f"Activity snapshot is an iCloud placeholder; restore a local copy: {key}"
        )
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != item["sha256"]:
        raise ValueError("Activity checksum mismatch: " + key)
    list(load(content))


def validate(root=ROOT):
    state = json.loads((Path(root) / "state/aviation_activity.json").read_text())
    errors = []
    for key, item in state["files"].items():
        if not item.get("sha256"):
            continue
        try:
            validate_snapshot(root, key, item)
        except Exception as exc:
            errors.append(f"{key}: {exc}")
    if errors:
        raise ValueError("; ".join(errors))
    print("Aviation activity snapshots validated")


if __name__ == "__main__":
    validate()
