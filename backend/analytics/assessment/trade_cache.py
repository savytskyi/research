"""Incremental reuse of verified petroleum-trade slices (see ASSESSMENT_INCREMENTAL.md).

The assessment re-read, SHA-256-verified, parsed and canonically re-hashed every
``data/derived/petroleum_trade`` slice (~21k files, ~12 GB) on every run. This cache keeps,
per slice, only what the assessment needs from it and what verification established:

* the producer's content SHA-256 (``index.json`` ``sha256``) the bytes were verified against,
* the filesystem identity observed around that verification (inode, size, mtime_ns, ctime_ns),
* the SHA-256 of the slice's canonical JSON (its frozen-input identity in the compact store),
* a lossless *reduction* of the rows: every row, in order, with only the fields
  ``assessment.trade.evaluate`` reads.

Nothing computed from the assessment cutoff is cached: freshness, windows, conversion,
partners and history metrics are recalculated every run from the reduced rows by the same
code that handles a freshly read slice.

A slice is reused only when all of these hold; otherwise it takes the original full path
(read, verify checksum, parse, freeze), which also refreshes its cache entry:

* the cache was written by identical reduction/verification code (``fingerprint``),
* the index entry names the same file and the same content SHA-256 as when verified,
* the file name carries that SHA-256 prefix (the producer's content addressing),
* ``os.stat`` of the path still returns the identity recorded around the verified read,
* the frozen object still exists in the compact store,
* the cache entry's own bytes match the SHA-256 recorded for them,
* the slice was fully re-verified within ``VERIFY_DAYS`` (a byte budget per run re-hashes the
  oldest verifications first, so every slice is re-hashed regularly).

A checksum mismatch found by that rotating re-verification means file identity can no longer
be trusted; the run then fully verifies every remaining slice and discards the cache index.
"""

import fcntl
import gzip
import hashlib
import inspect
import json
import os
import time
from datetime import date, timedelta
from pathlib import Path

from backend.storage.path_io import atomic_write_bytes

FORMAT = "oil-market-trade-cache-v1"
# Every field backend.analytics.assessment.trade.evaluate reads from a slice row. Rows keep only these keys
# (when present: a missing key stays missing, so errors are raised identically).
ROW_FIELDS = (
    "period",
    "partner_kind",
    "value",
    "partner",
    "partner_name",
    "share_pct",
    "share_change_pp",
    "partner_basis",
    "reexports",
    "hhi_lower_bound",
    "identified_coverage_pct",
)
VERIFY_DAYS = int(os.environ.get("ASSESSMENT_TRADE_VERIFY_DAYS", "7"))
VERIFY_BUDGET_BYTES = int(
    float(os.environ.get("ASSESSMENT_TRADE_VERIFY_BUDGET_MB", "1024")) * 2**20
)
FLUSH_SECONDS = 60


def reduce_rows(rows):
    return [{k: r[k] for k in ROW_FIELDS if k in r} for r in rows]


from backend.common.common import canonical_json_bytes as canonical


TRADE = Path(__file__).with_name("trade.py")


def trade_source(name):
    """Source text of a function in trade.py, which imports this module."""
    lines = TRADE.read_text(encoding="utf-8").splitlines(keepends=True)
    start = next(i for i, line in enumerate(lines) if line.startswith(f"def {name}("))
    return "".join(inspect.getblock(lines[start:]))


def fingerprint():
    """Identity of every piece of code whose behaviour a cache entry stands in for. Only that code: verifying all slices
    again takes more than a day on the archive disk, so an edit of the loop around it must not discard them."""
    from backend.analytics.assessment import calculations, cohorts, data, storage

    parts = [
        FORMAT,
        calculations.VERSION,
        storage.FORMAT,
        inspect.getsource(storage.canonical),
        inspect.getsource(data),
        inspect.getsource(cohorts.daily_rate),
        trade_source("total_points"),
        trade_source("evaluate"),
        repr(ROW_FIELDS),
        inspect.getsource(reduce_rows),
        inspect.getsource(TradeCache.record),
    ]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def identity(st):
    # No st_dev: APFS device numbers can change across reboots; the path fixes the volume.
    return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def content_addressed(entry):
    sha = entry.get("sha256")
    return (
        isinstance(sha, str)
        and len(sha) == 64
        and Path(entry.get("file", "")).name.endswith("-" + sha[:20] + ".json")
    )


class Hit:
    __slots__ = ("rows", "frozen")

    def __init__(self, rows, frozen):
        self.rows, self.frozen = rows, frozen


class TradeCache:
    def __init__(self, root, source_dir, *, today=None, store=None):
        self.root = Path(root)
        self.source = Path(source_dir)
        self.directory = self.root / "state/oil_market_trade_cache"
        self.today = today or date.today()
        self.store = store
        self.version = fingerprint()
        self.entries = self._read_index()
        if store is not None and hasattr(store, "preload"):
            store.preload(e.get("frozen") for e in self.entries.values())
        self.recorded = {}
        self.used = set()
        self.suspicious = None
        self.write_error = None
        self.last_flush = time.monotonic()
        self.counts = dict(
            reused=0, verified=0, reverified=0, recorded=0, cache_errors=0
        )
        # Oldest verifications first: the per-run budget re-hashes them before any others.
        horizon = (self.today - timedelta(days=VERIFY_DAYS)).isoformat()
        due = sorted(
            (e.get("verified_on", ""), f)
            for f, e in self.entries.items()
            if e.get("verified_on", "") <= horizon
        )
        self.reverify = set()
        budget = VERIFY_BUDGET_BYTES
        for _, f in due:
            size = self.entries[f]["identity"][1]
            if budget < size and self.reverify:
                break
            budget -= size
            self.reverify.add(f)
        self.overdue = len(due) - len(self.reverify)

    # ---- index ---------------------------------------------------------------------------
    def _read_index(self):
        try:
            value = json.loads(
                gzip.decompress((self.directory / "index.json.gz").read_bytes())
            )
            if (
                value.get("format") != FORMAT
                or value.get("fingerprint") != self.version
            ):
                return {}
            return value["entries"]
        except (OSError, ValueError, KeyError, TypeError, EOFError, gzip.BadGzipFile):
            return {}  # Missing or damaged index: every slice takes the full path once.

    def flush(self, *, final=False):
        """Never fails the assessment: an unwritable cache (full disk) only loses reuse."""
        if not self.recorded and not final:
            return
        try:
            self._flush(final)
        except OSError as exc:
            self.counts["cache_errors"] += 1
            self.write_error = str(exc)
        self.entries.update(self.recorded)
        self.recorded = {}
        self.last_flush = time.monotonic()

    def _flush(self, final):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / ".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            merged = {} if self.suspicious else self._read_index()
            merged.update(self.recorded)
            if final and not self.suspicious:
                # Keep only slices this run looked at: the cache stays the size of the live index.
                merged = {f: e for f, e in merged.items() if f in self.used}
            content = gzip.compress(
                canonical(
                    dict(format=FORMAT, fingerprint=self.version, entries=merged)
                ),
                mtime=0,
            )
            atomic_write_bytes(self.directory / "index.json.gz", content)
            if final:
                self._prune(merged)

    def _prune(self, entries):
        keep = {e["cache_file"] for e in entries.values()}
        cutoff = time.time() - 3600  # never race a concurrent writer's fresh entry
        for sub in self.directory.iterdir():
            if not sub.is_dir():
                try:  # temporary files of an index write interrupted by a kill
                    if (
                        sub.name.startswith("index.json.gz.")
                        and sub.stat().st_mtime < cutoff
                    ):
                        sub.unlink()
                except OSError:
                    pass
                continue
            for path in sub.iterdir():
                name = f"{sub.name}/{path.name}"
                try:
                    if name not in keep and path.stat().st_mtime < cutoff:
                        path.unlink()
                except OSError:
                    pass

    # ---- lookup / record -----------------------------------------------------------------
    def unchanged(self, entry):
        """The frozen identity of a slice that is still the file verified before, or None."""
        file = entry.get("file")
        self.used.add(file)
        if self.suspicious or file in self.reverify:
            return None
        cached = self.entries.get(file)
        if (
            not cached
            or cached["sha256"] != entry.get("sha256")
            or not content_addressed(entry)
        ):
            return None
        try:
            if identity(os.stat(self.source / file)) != cached["identity"]:
                return None
        except OSError:
            self.counts["cache_errors"] += 1
            return None
        if self.store is not None and not self.store.has(cached["frozen"]):
            return None
        return cached["frozen"]

    def lookup(self, entry):
        if self.unchanged(entry) is None:
            return None
        cached = self.entries[entry["file"]]
        try:
            content = gzip.decompress(
                (self.directory / cached["cache_file"]).read_bytes()
            )
            if hashlib.sha256(content).hexdigest() != cached["cache_sha256"]:
                raise ValueError("cache entry checksum mismatch")
            value = json.loads(content)
            if (
                value["source_sha256"] != cached["sha256"]
                or value["frozen_sha256"] != cached["frozen"]
            ):
                raise ValueError("cache entry identity mismatch")
        except (OSError, ValueError, KeyError, TypeError, EOFError, gzip.BadGzipFile):
            self.counts["cache_errors"] += 1
            return None
        self.counts["reused"] += 1
        return Hit(value["rows"], cached["frozen"])

    def stat(self, entry):
        try:
            return identity(os.stat(self.source / entry["file"]))
        except (OSError, KeyError, TypeError):
            return None

    def verified(self, entry, before, after):
        """The full path verified this slice's bytes. A re-verification (same file, unchanged identity)
        succeeded too; any failure of one is reported through ``mismatch``."""
        self.counts["verified"] += 1
        if entry.get("file") in self.reverify:
            self.counts["reverified"] += 1

    def mismatch(self, entry):
        """The full path rejected a slice whose identity was unchanged since a verified read."""
        cached = self.entries.get(entry.get("file"))
        if (
            cached
            and cached["sha256"] == entry.get("sha256")
            and self.stat(entry) == cached["identity"]
        ):
            self.suspicious = entry.get("file")
            self.entries = {}

    def record(self, entry, frozen, rows, before, after):
        if (
            self.suspicious
            or before is None
            or before != after
            or not content_addressed(entry)
        ):
            return  # The file changed during the read, or is not content addressed: never cached.
        reduced = reduce_rows(rows)
        content = canonical(
            dict(
                format=FORMAT,
                source_sha256=entry["sha256"],
                frozen_sha256=frozen,
                rows=reduced,
            )
        )
        sha = hashlib.sha256(content).hexdigest()
        name = f"{entry['sha256'][:2]}/{entry['sha256']}-{self.version[:12]}.json.gz"
        path = self.directory / name
        try:
            if not path.exists():
                atomic_write_bytes(
                    path, gzip.compress(content, compresslevel=6, mtime=0)
                )
        except OSError as exc:
            self.counts["cache_errors"] += 1
            self.write_error = str(exc)
            return
        self.recorded[entry["file"]] = dict(
            sha256=entry["sha256"],
            identity=before,
            frozen=frozen,
            cache_file=name,
            cache_sha256=sha,
            verified_on=self.today.isoformat(),
        )
        self.counts["recorded"] += 1
        if time.monotonic() - self.last_flush > FLUSH_SECONDS:
            self.flush()  # a timed-out run keeps what it verified

    def report(self):
        return dict(
            self.counts,
            reverify_due=len(self.reverify),
            reverify_overdue=self.overdue,
            identity_mismatch=self.suspicious,
            write_error=self.write_error,
            verify_days=VERIFY_DAYS,
            verify_budget_bytes=VERIFY_BUDGET_BYTES,
        )
