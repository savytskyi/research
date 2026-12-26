"""Validate the committed snapshot and its immutable archive before publication."""

from pathlib import Path
import hashlib
import json
from backend.common.common import ROOT
from backend.collectors.entsog.adapter import load
from backend.markets.energy.models import digest


def validate(root=ROOT):
    root = Path(root)
    path = root / "data/clean/entsog/flows.json"
    content = path.read_bytes()
    snapshot = json.loads(content)
    if snapshot.get("integrity_sha256") != digest(
        {k: v for k, v in snapshot.items() if k != "integrity_sha256"}
    ):
        raise ValueError("ENTSOG snapshot integrity mismatch")
    hashes = {
        (w["raw_sha256"], w.get("raw_extension", "json"))
        for w in snapshot["windows"].values()
    }
    hashes.update(
        (a["catalogue_sha256"], "json")
        for a in snapshot.get("archive_files", {}).values()
    )
    hashes.update(
        (a["raw_sha256"], "csv") for a in snapshot.get("archive_files", {}).values()
    )
    hashes.update((sha, "json") for sha in snapshot.get("config_history", {}).values())
    if snapshot.get("connections_sha256"):
        hashes.add((snapshot["connections_sha256"], "json"))
    if snapshot.get("reference_sha256"):
        hashes.add((snapshot["reference_sha256"], "json"))
    for raw_sha, extension in hashes:
        raw = root / "data/raw/entsog" / f"{raw_sha}.{extension}"
        if not raw.exists() or hashlib.sha256(raw.read_bytes()).hexdigest() != raw_sha:
            raise ValueError("ENTSOG source response archive checksum mismatch")
    count = sum(1 for _ in load(content))
    if not count:
        raise ValueError("No committed ENTSOG windows")
    print(
        f"Validated {count} ENTSOG series / {len(snapshot['windows'])} committed windows"
    )
    return count


if __name__ == "__main__":
    validate()
