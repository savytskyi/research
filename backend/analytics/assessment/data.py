"""Verified local inputs and compact histories of the pinned energy generation. No fetching."""

import hashlib
import json
import os
import zlib
from pathlib import Path


def strict_json(content):
    def reject(value):
        raise ValueError("Non-finite JSON constant: " + value)

    return json.loads(content, parse_constant=reject)


def verified(directory, entry):
    directory = Path(directory).resolve()
    path = (directory / entry["file"]).resolve()
    if not path.is_relative_to(directory) or path.suffix != ".json":
        raise ValueError("Invalid input path")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError("Input checksum mismatch")
    return strict_json(content)


class CatalogUnpublished(FileNotFoundError):
    """The energy catalog has no published generation yet (fundamentals.duckdb, written by energy/sync.py)."""


INVENTORY_FIELDS = ("ownership", "measure", "definition")


def catalog(root, generation=None):
    """Every series of one published energy generation (energy/catalog.py), pinned for the whole assessment.

    Items carry ``generation`` and ``revision_cutoff`` (their source's cutoff in that generation) and ``sha256`` (the
    history fingerprint); inventory series also the inventory index's ownership/measure/definition. Later collection
    and publications never change what this generation returns."""
    from backend.markets.energy.catalog import Catalog, NotPublished

    try:
        context = Catalog(root).at(generation)
        view = context.__enter__()
    except NotPublished as error:
        raise CatalogUnpublished(
            f"energy catalog not published yet ({error}); energy/sync.py publishes a generation after normalization and "
            "the assessment runs again after the next publication"
        ) from None
    try:
        value = view.document(public=None)
        inventory = {s["id"]: s for s in view.inventory_view()["series"]}
    finally:
        context.__exit__(None, None, None)
    for item in value["series"]:
        item["revision_cutoff"] = view.cutoff(item["source"])
        extra = inventory.get(item["id"])
        if extra:
            item.update({k: v for k, v in extra.items() if k in INVENTORY_FIELDS})
    value.update(ruleset=view.info["ruleset"], _publication=view.summary())
    return value


def energy_ref(item):
    """The saved-assessment input reference of a catalog series: an ``energy-db`` reference (generation, revision
    cutoff, history fingerprint), reproduced by energy/catalog.py reproduce; a legacy object reference for items of
    the former file publication (saved inputs only)."""
    if item.get("generation") is not None:
        return dict(
            directory="energy-db",
            file=f"energy-db/{item['generation']}/{item['id']}",
            series_id=item["id"],
            generation=item["generation"],
            revision_cutoff=item["revision_cutoff"],
            sha256=item["sha256"],
        )
    return dict(directory="energy", file=item["file"], sha256=item["sha256"])


def energy_history(root, item):
    """The verified history payload of a catalog series (energy-db generation, or a legacy object)."""
    if item.get("generation") is None:
        return verified(Path(root) / "data/energy", item)
    from backend.markets.energy.catalog import reproduce

    return reproduce(root, energy_ref(item))


class Histories:
    """Compact, verified histories of catalog series for one assessment run. No files: since 2026-12-08 every history is
    read from the pinned energy generation in fundamentals.duckdb (batched, verified against its fingerprint), and the
    histories a later step reads again are kept in this process, zlib-compressed, within ``KEEP_BYTES``.

    The former cache wrote one file per series (state/oil_market_history_cache/<sha>-<sha>.json, ~105k files) and a
    ~170 MB index; it duplicated the observations the generation already stores and is no longer read or written.
    Age/completeness are always recalculated at the assessment cutoff.
    """

    KEEP_BYTES = int(float(os.environ.get("ASSESSMENT_HISTORY_KEEP_MB", "768")) * 2**20)

    def __init__(self, root):
        self.root = Path(root)
        self._kept = {}  # (sha256, id) -> zlib(canonical compact history)
        self._kept_bytes = 0
        self._keep = set()
        self._planned = {}
        self._buffer = {}
        self._stream = None
        self._generation = None
        self.counts = dict(loaded=0, reused=0, single=0, kept=0, dropped=0)

    def prefetch(self, items, keep=None):
        """Announce the energy-db series about to be loaded, in load order: they are then read in batches
        (energy/catalog.py View.histories) instead of one database read per series. ``keep``: ids to retain in memory
        once loaded (a later step loads them again). Histories already retained are not read."""
        if keep is not None:
            self._keep = set(keep)
        wanted = [
            m
            for m in items
            if m.get("generation") is not None
            and (m["sha256"], m["id"]) not in self._kept
        ]
        self._planned = {m["id"]: m for m in wanted}
        self._buffer = {}
        self._stream = None
        if wanted:
            from backend.markets.energy.catalog import Catalog, View

            generation = wanted[0]["generation"]
            same = [m["id"] for m in wanted if m["generation"] == generation]
            self._stream = View(Catalog(self.root), generation).histories(
                same
            )  # short reads per batch, no lock held
            self._generation = generation

    def _prefetched(self, meta):
        """The prefetched payload of ``meta`` (None when it was not announced)."""
        if (
            meta["id"] not in self._planned
            or meta.get("generation") != self._generation
        ):
            return None
        while meta["id"] not in self._buffer:
            try:
                sid, sha, payload, error = next(self._stream)
            except StopIteration:
                return None
            self._buffer[sid] = (sha, payload, error)
        sha, payload, error = self._buffer.pop(meta["id"])
        self._planned.pop(meta["id"], None)
        if error is not None:
            raise ValueError(str(error))
        if (
            sha != meta["sha256"]
        ):  # verified against its generation's fingerprint, which the item must name
            raise ValueError(
                f"energy series {meta['id']}: history does not match its catalog fingerprint"
            )
        return payload

    def load(self, meta):
        sha = meta["sha256"]
        kept = self._kept.get((sha, meta["id"]))
        if kept is not None:
            self.counts["reused"] += 1
            return strict_json(zlib.decompress(kept))
        payload = self._prefetched(meta)
        if payload is None:
            self.counts["single"] += 1
            payload = energy_history(self.root, meta)
        if payload.get("meta", {}).get("id", meta["id"]) != meta["id"]:
            raise ValueError("Energy object does not match selected series")
        points = []
        last = len(payload["points"]) - 64
        for i, p in enumerate(payload["points"]):
            row = {"date": p["date"], "value": p.get("value")}
            row.update(
                {key: p[key] for key in ("available_at", "published_at") if key in p}
            )
            if i >= last:
                row.update(
                    {
                        k: p[k]
                        for k in ("revision_id", "raw_sha256", "recorded_at")
                        if k in p
                    }
                )
            if meta.get("commodity") == "weather":
                row["metadata"] = {
                    k: v
                    for k, v in p.get("metadata", {}).items()
                    if k in ("coverage", "normal", "normal_coverage", "station_count")
                }
            points.append(row)
        result = dict(
            source_sha256=sha,
            meta_id=meta["id"],
            points=points,
            warnings=payload.get("warnings", []),
        )
        self.counts["loaded"] += 1
        if meta["id"] in self._keep:
            packed = zlib.compress(
                json.dumps(
                    result, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode(),
                1,
            )
            if self._kept_bytes + len(packed) <= self.KEEP_BYTES:
                self._kept[(sha, meta["id"])] = packed
                self._kept_bytes += len(packed)
                self.counts["kept"] += 1
            else:
                self.counts["dropped"] += 1
        return result

    def report(self):
        return dict(self.counts, kept_mb=round(self._kept_bytes / 2**20, 1))
