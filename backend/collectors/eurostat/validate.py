"""Validate committed Eurostat snapshots and checksums before normalization."""

import hashlib
import json
from backend.common.common import ROOT
from backend.collectors.eurostat.adapter import load, snapshot_name, snapshot_paths


def validate(root=ROOT):
    state = json.loads((root / "state/eurostat_sync.json").read_text())
    if state["status"] != "ok":
        raise ValueError("Eurostat collection incomplete")
    paths = snapshot_paths(root)
    if not paths:
        raise ValueError("No Eurostat snapshots")
    for path in paths:
        content = path.read_bytes()
        if (
            hashlib.sha256(content).hexdigest()
            != state["files"][snapshot_name(path)]["sha256"]
        ):
            raise ValueError(f"Checksum mismatch: {path.name}")
        if not list(load(content)):
            raise ValueError(f"Empty snapshot: {path.name}")
    print(f"Validated {len(paths)} Eurostat snapshots")


if __name__ == "__main__":
    validate()
