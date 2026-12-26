"""Bounded processing for sync_all; persistent ingestion lives in stream.py.

FROZEN as a scheduled stage (orchestration/tiers.py FROZEN): runs only with
--include-frozen or directly. ``process``/``atomic_json`` remain the library used by russian_seaborne.
"""

import argparse
import csv
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import tempfile

from backend.analytics.tanker_activity.core import (
    database,
    digest,
    load_config,
    permission,
    replay,
    rows,
    stamp,
    store,
    utcnow,
    validate_movements,
)
from backend.analytics.tanker_activity.sanctions import refresh, screen
from backend.common.paths import ROOT


def atomic_json(path, value):
    # Same temp-file/replace contract as backend.common.common, without importing pandas.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


IMPORT_BATCH = 5000  # messages per import transaction (bounded: the physical database is released between batches)


def import_file(db, path, source, config, received_at):
    rights = permission(config, source)
    count = 0
    with path.open(encoding="utf-8-sig") as f:
        payloads = (
            csv.DictReader(f)
            if path.suffix.lower() == ".csv"
            else (json.loads(line) for line in f if line.strip())
        )
        while True:
            batch = list(itertools.islice(payloads, IMPORT_BATCH))
            if not batch:
                break
            with (
                db.write()
            ):  # store() joins this transaction (nested storage writes share it)
                for payload in batch:
                    store(db, payload, source, received_at, rights)
            count += len(batch)
    return count


def process(root, config, db, as_of, references=()):
    # One read gives a consistent raw/reception cutoff even while ingestion runs; the replay runs after the read is
    # released, so stream writes are not held up. Sanctions snapshots are selected by fetched_at <= as_of (screen),
    # and only this serialized processor (refresh, under the sync lock) writes them.
    with db.read() as con:
        raw = rows(con, "SELECT * FROM raw ORDER BY received_at,id")
        reception = rows(
            con,
            'SELECT * FROM reception WHERE "at"<=? ORDER BY "at", id',
            [stamp(as_of).isoformat()],
        )
    result = replay(raw, config, as_of)
    result["sanctions"] = screen(db, result)
    result["reception_log"] = reception
    result["validation"] = validate_movements(result, references)
    result["source_status"] = {
        k: {
            "enabled": v["enabled"],
            "reason": v.get("reason"),
            "rights_reference": v["rights_reference"],
        }
        for k, v in config["source_permissions"].items()
    }
    result["collection_status"] = (
        "permissions_blocked"
        if not config["source_permissions"]["aisstream"]["enabled"]
        else "no_reception"
        if not result["raw_count"]
        else "observations_available"
    )
    return result


def publish(root, result, current=True):
    revision = digest(result)
    out = root / "data/derived/tanker_activity"
    atomic_json(out / "versions" / (revision + ".json"), result)
    if current:
        # Publish only after durable evidence generation exists. The API checks
        # this hash before returning any metrics; failed writes preserve current.
        atomic_json(
            out / "current.json",
            {
                "methodology_id": result["methodology_id"],
                "experimental": True,
                "revision_id": revision,
                "history_path": f"data/derived/tanker_activity/versions/{revision}.json",
                "history_sha256": hashlib.sha256(
                    (out / "versions" / (revision + ".json")).read_bytes()
                ).hexdigest(),
            },
        )
    return revision


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path)
    # Application root of the evidence tables (physical storage database); the legacy
    # <root>/data/raw/tanker_activity/evidence.sqlite path is accepted and names its root.
    p.add_argument("--database", type=Path, default=ROOT)
    p.add_argument("--import-file", type=Path)
    p.add_argument("--source", choices=("aisstream", "noaa", "dma", "local_receiver"))
    p.add_argument(
        "--received-at",
        help="Documented original availability; defaults to import time, not historical observation time",
    )
    p.add_argument(
        "--as-of",
        help="Replay cutoff; writes immutable version only, preserving current dashboard",
    )
    p.add_argument(
        "--references",
        type=Path,
        help="JSON list of externally confirmed movement references",
    )
    p.add_argument("--offline", action="store_true")
    args = p.parse_args()
    config = load_config(ROOT, args.config)
    # Serialize bounded processors; stream ingestion can continue independently.
    lock_path = ROOT / "state/tanker_activity.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = lock_path.open("a")
    fcntl.flock(lock, fcntl.LOCK_EX)
    now = utcnow()
    db = database(args.database)
    if args.import_file:
        if not args.source:
            p.error("--source required with --import-file")
        print(
            "Imported",
            import_file(
                db, args.import_file, args.source, config, args.received_at or now
            ),
            "messages",
        )
    statuses = refresh(db, config, now) if not args.offline and not args.as_of else {}
    reference_path = args.references or ROOT / config["confirmed_movements_file"]
    references = (
        json.loads(reference_path.read_text()) if reference_path.exists() else []
    )
    if any(r.get("sample_kind") == "synthetic" for r in references):
        raise ValueError(
            "Synthetic reference movements belong in tests, not the production pilot"
        )
    result = process(ROOT, config, db, args.as_of or utcnow(), references)
    result["sanctions_refresh"] = statuses
    revision = publish(ROOT, result, current=not bool(args.as_of))
    db.close()
    lock.close()
    print(
        json.dumps(
            {
                "revision": revision,
                "collection_status": result["collection_status"],
                "raw_messages": result["raw_count"],
                "regions": result["regions"],
                "validation": result["validation"],
                "sanctions_refresh": statuses,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
