"""Check each committed GIE snapshot before normalized publication."""

import hashlib
import json
from backend.common.common import ROOT
from backend.collectors.gie.adapter import load


def validate(root=ROOT):
    state = json.loads((root / "state/gie_sync.json").read_text())
    count = 0
    for path in (root / "data/clean/gie").glob("*.json"):
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != state["files"].get(path.stem, {}).get(
            "sha256"
        ):
            raise ValueError(f"GIE checksum mismatch: {path.stem}")
        if not list(load(content)):
            raise ValueError("Empty GIE snapshot")
        count += 1
    print(f"Validated {count} GIE snapshots; collection status: {state['status']}")


if __name__ == "__main__":
    validate()
