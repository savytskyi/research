"""Check committed BTS snapshots before catalog ingestion."""

import hashlib
import json
from backend.collectors.aviation.bts import DATASETS, load
from backend.common.common import ROOT


def validate(root=ROOT):
    state = json.loads((root / "state/aviation_bts.json").read_text())
    if state["status"] != "ok":
        raise ValueError("BTS aviation collection incomplete")
    for dataset in DATASETS:
        content = (root / f"data/clean/aviation/{dataset}.json").read_bytes()
        if hashlib.sha256(content).hexdigest() != state["files"][dataset]["sha256"]:
            raise ValueError("BTS snapshot checksum mismatch")
        list(load(content))
    print("BTS aviation snapshots validated")


if __name__ == "__main__":
    validate()
