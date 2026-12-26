"""Immutable monthly shipping partitions; unchanged files stay referenced by manifest."""

import gzip
import io
import json
import os
from collections import defaultdict
from backend.collectors.monitoring.official_store import digest
from backend.storage.path_io import data_digest, read_data_bytes


class Tables(dict):
    """In-process validation/derivation baseline, never serialized as source data."""

    baseline = None
    loaded_regions = None


def partition_rows(name, rows):
    groups = defaultdict(list)
    homes = {}
    for row in rows:
        if name == "revisions":
            month = homes.setdefault(row["record_id"], row["observation_date"][:7])
        else:
            month = row["date"][:7]
        key = "/".join((row["region_id"], row["product"], row["region_sha256"], month))
        groups[key].append(row)
    return dict(sorted(groups.items()))


def read(root, entry, region_ids=None):
    if entry.get("encoding") == "partitioned-json-v1":
        if digest(entry["partitions"]) != entry["sha256"]:
            raise ValueError("GFW shipping partition index checksum mismatch")
        return [
            row
            for key, part in sorted(entry["partitions"].items())
            if region_ids is None or key.split("/")[0] in region_ids
            for row in read(root, part)
        ]
    path = (root / entry["path"]).resolve()
    if not path.is_relative_to((root / "data/clean/gfw_shipping/versions").resolve()):
        raise ValueError("Invalid shipping snapshot path")
    content = read_data_bytes(path)
    if digest(content) != entry["sha256"]:
        raise ValueError("GFW shipping snapshot checksum mismatch")
    if entry.get("encoding") == "gzip-json":
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)
    if entry.get("encoding") in (None, "json"):
        return json.loads(content)
    raise ValueError("Unsupported shipping snapshot encoding")


def write(root, folder, name, value, previous=None, dirty=None, region_ids=None):
    previous = previous or {}
    if name in ("revisions", "daily"):
        old = previous.get("partitions", {})
        parts = {
            key: part
            for key, part in old.items()
            if region_ids is not None and key.split("/")[0] not in region_ids
        }
        for key, rows in partition_rows(name, value).items():
            if dirty is not None and key not in dirty and key in old:
                parts[key] = old[key]
                continue
            semantic = digest(rows)
            if old.get(key, {}).get("content_sha256") == semantic:
                parts[key] = old[key]
            else:
                part = write(root, folder, name + "-" + digest(key), rows)
                parts[key] = dict(part, content_sha256=semantic)
        return {
            "encoding": "partitioned-json-v1",
            "partitions": parts,
            "sha256": digest(parts),
        }
    semantic = digest(value)
    if previous.get("content_sha256") == semantic:
        return previous
    path = folder / (name + ".json.gz")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    try:
        with temp.open("wb") as raw:
            with gzip.GzipFile(
                filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=1
            ) as compressed:
                with io.TextIOWrapper(compressed, encoding="utf-8") as stream:
                    json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return {
        "path": str(path.relative_to(root)),
        "encoding": "gzip-json",
        "sha256": data_digest(path),
        "content_sha256": semantic,
    }


def checkpoint(tables, manifest):
    tables.baseline = {
        "revisions": {r["revision_id"] for r in tables["revisions"]},
        "coverage": {digest(q) for q in tables["coverage"]},
        "withdrawals": {digest(w) for w in manifest.get("withdrawals", [])},
    }
