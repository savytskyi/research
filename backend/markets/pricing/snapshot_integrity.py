"""Register of damaged futures quote snapshots, and the nightly check that finds them.

Retained snapshots are content addressed, so a file whose content no longer matches its name is damaged. Readers skip
such a file and record it here: the file stays where it is, the gap stays visible on the Data Sources page after the
snapshot leaves the days preparation reads, and new prices keep publishing. Quotes cannot be requested again for a past
moment, so an entry is settled only when the same content is retained again (``contracts.retain``).

    python -m backend.markets.pricing.snapshot_integrity      # check every retained snapshot
"""

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from backend.common.common import atomic_write_json, utc_now
from backend.common.paths import ROOT

log = logging.getLogger(__name__)
REGISTER = "state/futures_snapshot_integrity.json"


def digest_of(snapshot):
    content = json.dumps(
        snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    return hashlib.sha256(content).hexdigest()


def read_envelope(path):
    envelope = json.loads(Path(path).read_text())
    digest = digest_of(envelope["snapshot"])
    if envelope["sha256"] != digest or Path(path).stem != digest:
        raise ValueError("Retained market snapshot checksum mismatch")
    return envelope


def load(root):
    try:
        value = json.loads((Path(root) / REGISTER).read_text())
    except (FileNotFoundError, ValueError):
        return {"files": []}
    return value if isinstance(value.get("files"), list) else {"files": []}


def describe(root, path, reason):
    path = Path(path)
    content = path.read_bytes()
    day = path.parent.name if path.parent.parent.name == "intraday" else None
    return dict(
        path=path.relative_to(root).as_posix(),
        kind="quotes" if day else "settlement",
        trading_date=day,
        bytes=len(content),
        zero_bytes=content.count(0),
        file_sha256=hashlib.sha256(content).hexdigest(),
        written_at=datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(
            timespec="seconds"
        ),
        reason=f"{type(reason).__name__}: {reason}",
        state="damaged",
        detected_at=utc_now(),
    )


def publish(root, files, **checked):
    """Write the register in the form the Data Sources page reads (``summary`` in config/data_sources.json)."""
    previous = load(root)
    damaged = [row for row in files if row["state"] == "damaged"]
    verified = checked.get("verified", previous.get("counts", {}).get("verified_files"))
    atomic_write_json(
        dict(
            status="damage_recorded" if damaged else "ok",
            generated_at=utc_now(),
            checked_at=checked.get("checked_at", previous.get("checked_at")),
            counts=dict(verified_files=verified, damaged_files=len(damaged)),
            errors=[
                dict(
                    item=f"{row['trading_date'] or 'settlement'} {row['kind']}",
                    error=f"Damaged file kept, not used: {row['path']} ({row['reason']})",
                )
                for row in damaged
            ],
            files=files,
        ),
        Path(root) / REGISTER,
    )


def record(root, path, reason):
    """Remember one damaged file. Never fails the reader that found it."""
    root = Path(root)
    log.warning("Damaged futures snapshot skipped: %s (%s)", path, reason)
    try:
        entry = describe(root, path, reason)
        files = load(root)["files"]
        known = {(row["path"], row["file_sha256"]) for row in files}
        if (entry["path"], entry["file_sha256"]) not in known:
            publish(root, files + [entry])
    except OSError as exc:
        log.warning("Damaged snapshot could not be recorded: %s", exc)


def settle(root, path, kept_as):
    """The same content was retained again; the damaged bytes were kept under ``kept_as``."""
    root = Path(root)
    name = Path(path).relative_to(root).as_posix()
    files = [
        dict(row, state="recovered", recovered_at=utc_now(), kept_as=kept_as)
        if row["path"] == name and row["state"] == "damaged"
        else row
        for row in load(root)["files"]
    ]
    publish(root, files)


def verify(root=ROOT):
    """Check every retained snapshot of every source; returns the entries found for the first time."""
    root = Path(root)
    base = root / "data/clean/pricing/contracts"
    if not base.is_dir():
        raise FileNotFoundError(f"Snapshot storage is not available: {base}")
    files = load(root)["files"]
    known = {(row["path"], row["file_sha256"]) for row in files}
    found, verified = [], 0
    for path in sorted(base.rglob("*.json")):
        try:
            read_envelope(path)
            verified += 1
        except (ValueError, KeyError, TypeError) as exc:
            entry = describe(root, path, exc)
            if (entry["path"], entry["file_sha256"]) not in known:
                found.append(entry)
    publish(root, files + found, verified=verified, checked_at=utc_now())
    return found


def main():
    found = verify()
    counts = load(ROOT)["counts"]
    print(
        f"{counts['verified_files']} snapshots verified, {counts['damaged_files']} damaged, {len(found)} new"
    )
    for row in found:
        print(f"NEW {row['path']}: {row['reason']}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
