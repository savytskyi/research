"""Publish immutable petroleum trade partitions and update the manifest."""

import hashlib
import json

from backend.common.common import atomic_write_bytes, atomic_write_json, utc_now


NORMALIZATION_VERSION = 7


def mapping_digest(root, source=None):
    content = (root / "config/petroleum_trade.json").read_bytes()
    national = root / "config/bilateral_trade.json"
    if national.exists():
        content += national.read_bytes()
    epdk = root / "config/epdk_countries.json"
    if source == "EPDK regulatory" and epdk.exists():
        content += epdk.read_bytes()
    schedule = root / "config/us_schedule_b.json"
    if source == "Census" and schedule.exists():
        content += schedule.read_bytes()
    return hashlib.sha256(content).hexdigest()


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def commit(
    root, manifest, task, content, rows, *, fetched_at=None, persist_manifest=True
):
    fetched_at = fetched_at or utc_now()
    digest = hashlib.sha256(content).hexdigest()
    raw = f"data/raw/petroleum_trade/{digest}.json"
    atomic_write_bytes(root / raw, content)
    old = manifest["partitions"].get(task["id"])
    first_seen_at = (
        (old.get("first_seen_at") or old.get("checked_at")) if old else fetched_at
    )

    # Each monthly observation has its own arrival date, even in growing annual files.
    def identity(row):
        return tuple(
            row.get(k)
            for k in (
                "source",
                "reporter",
                "flow",
                "district",
                "period",
                "code",
                "partner",
            )
        )

    prior = {}
    if old:
        previous_content = (root / old["file"]).read_bytes()
        if hashlib.sha256(previous_content).hexdigest() != old["sha256"]:
            raise ValueError("Previous trade snapshot checksum mismatch")
        previous = json.loads(previous_content)
        prior = {identity(r): r for r in previous["rows"]}
    for row in rows:
        before = prior.get(identity(row), {})
        dates = before.get("measure_first_seen_at", {})
        row["measure_first_seen_at"] = {
            m: dates.get(m)
            or (
                before.get("first_seen_at") or previous.get("fetched_at")
                if m in before.get("measures", {})
                else None
            )
            or fetched_at
            for m in row["measures"]
        }
        row["first_seen_at"] = min(
            row["measure_first_seen_at"].values(), default=fetched_at
        )
    mapping_sha = mapping_digest(root, task["source"])
    envelope = dict(
        normalization_version=NORMALIZATION_VERSION,
        mapping_sha256=mapping_sha,
        task=task,
        rows=rows,
        raw=raw,
        raw_sha256=digest,
        fetched_at=fetched_at,
        first_seen_at=first_seen_at,
        normalized_at=utc_now(),
    )
    clean_content = json.dumps(envelope, sort_keys=True, allow_nan=False).encode()
    clean_sha = hashlib.sha256(clean_content).hexdigest()
    clean = f"data/clean/petroleum_trade/partitions/{clean_sha}.json"
    atomic_write_bytes(root / clean, clean_content)
    entry = dict(
        normalization_version=NORMALIZATION_VERSION,
        mapping_sha256=mapping_sha,
        file=clean,
        sha256=clean_sha,
        raw_sha256=digest,
        checked_at=fetched_at,
        first_seen_at=first_seen_at,
        source=task["source"],
        records=len(rows),
    )
    if old and (
        old["raw_sha256"] != digest
        or old.get("mapping_sha256") != mapping_sha
        or old.get("normalization_version") != NORMALIZATION_VERSION
    ):
        # Append-only, crash-safe event. Old clean and raw snapshots remain readable.
        event = dict(
            kind="source_revision"
            if old["raw_sha256"] != digest
            else "normalization_change",
            partition=task["id"],
            previous=old,
            current=entry,
            seen_at=utc_now(),
        )
        atomic_write_json(
            event, root / f"data/clean/petroleum_trade/revisions/{clean_sha}.json"
        )
    manifest["partitions"][task["id"]] = entry
    if persist_manifest:
        atomic_write_json(manifest, root / "data/clean/petroleum_trade/manifest.json")
