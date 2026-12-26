"""Content-addressed source payloads with immutable first-capture receipts.

Capture time proves local possession, never historical publication. Unchanged payloads
retain their first receipt; a later A->B->A transition is retained by the catalog.
"""

import hashlib
from pathlib import Path
from backend.common.common import atomic_write_bytes, atomic_write_json, utc_now
from backend.common.file_lock import locked


def capture(root, source, dataset, content, source_url, *, retrieved_at=None):
    root = Path(root)
    sha = hashlib.sha256(content).hexdigest()
    base = root / "data/raw" / source / "snapshots"
    path = base / (sha + ".bin")
    receipt = base / dataset / (sha + ".json")
    with locked(root, source + "_snapshots"):
        if not path.exists():
            atomic_write_bytes(path, content)
        elif hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise ValueError("Immutable source snapshot checksum mismatch")
        if not receipt.exists():
            atomic_write_json(
                {
                    "source": source,
                    "dataset": dataset,
                    "source_url": source_url,
                    "source_version": sha,
                    "raw_path": str(path.relative_to(root)),
                    "raw_sha256": sha,
                    "first_seen_at": retrieved_at or utc_now(),
                    "publication_date": None,
                    "revision_date": None,
                    "availability_quality": "first_seen_only",
                },
                receipt,
            )
    return str(receipt.relative_to(root))
