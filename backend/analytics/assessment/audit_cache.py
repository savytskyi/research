"""Reuse of per-history audit metrics for unchanged, previously verified histories (ASSESSMENT_INCREMENTAL.md).

``history_metrics(points, frequency, as_of)`` depends on ``as_of`` only through which points have a
completed period. Once ``as_of`` is on or after the period end of every point, the metrics are a pure
function of the points, and the points are a pure function of the catalog's content SHA-256 for the
series (normalized energy objects are content addressed and immutable). An entry keyed by
(source SHA-256, series id, frequency) therefore stands in for loading, verifying and measuring that
history again, provided:

* it was recorded from a successful verified load by identical audit/history code (``fingerprint``),
* the cutoff is on or after its ``complete_through`` (otherwise it is recalculated),
* it was re-verified within ``VERIFY_DAYS``: a per-run budget re-loads the oldest entries through the
  full path and compares; any difference discards the whole cache for the run.

Age, freshness, completeness and every summary are still calculated each run from the catalog metadata.
New, replaced or revised histories have a new SHA-256 and take the full path; malformed or unverifiable
histories are never cached, so they fail exactly as before.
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

FORMAT = "oil-market-audit-cache-v1"
VERIFY_DAYS = int(os.environ.get("ASSESSMENT_AUDIT_VERIFY_DAYS", "7"))
VERIFY_BUDGET = int(
    os.environ.get("ASSESSMENT_AUDIT_VERIFY_BUDGET", "20000")
)  # histories per run
FLUSH_SECONDS = 300


def fingerprint():
    from backend.analytics.assessment import calculations, data

    parts = [
        FORMAT,
        calculations.VERSION,
        Path(__file__).with_name("audit.py").read_text(encoding="utf-8"),
        inspect.getsource(calculations),
        inspect.getsource(data),
        Path(__file__).read_text(),
    ]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def key(meta):
    sha, frequency = meta.get("sha256"), meta.get("frequency")
    if not isinstance(sha, str) or not isinstance(frequency, str):
        return None
    return f"{sha}|{meta.get('id')}|{frequency}"


from backend.common.common import canonical_json_bytes as canonical


class MetricsCache:
    def __init__(self, root, *, today=None):
        self.directory = Path(root) / "state/oil_market_audit_cache"
        self.today = today or date.today()
        self.version = fingerprint()
        self.entries = self._read()
        self.recorded = {}
        self.used = set()
        self.suspicious = None
        self.write_error = None
        self.last_flush = time.monotonic()
        self.counts = dict(reused=0, recorded=0, reverified=0, not_complete=0)
        horizon = (self.today - timedelta(days=VERIFY_DAYS)).isoformat()
        due = sorted((e[2], k) for k, e in self.entries.items() if e[2] <= horizon)
        self.reverify = {k for _, k in due[:VERIFY_BUDGET]}
        self.overdue = max(0, len(due) - VERIFY_BUDGET)

    def _read(self):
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
            return {}

    def lookup(self, meta, as_of):
        k = key(meta)
        if k is None:
            return None
        self.used.add(k)
        entry = None if self.suspicious else self.entries.get(k)
        if entry is None or k in self.reverify:
            return None
        if as_of.isoformat() < entry[1]:
            self.counts["not_complete"] += 1
            return None
        self.counts["reused"] += 1
        return dict(entry[0])

    def record(self, meta, points, metrics, period_end, as_of):
        k = key(meta)
        if k is None or self.suspicious:
            return
        try:  # recording never changes the audit's result: anything unexpected is just not cached
            through = max(
                (period_end(p["date"], meta["frequency"]) for p in points), default=None
            )
            through = through.isoformat() if through else ""
            if as_of.isoformat() < through:
                return  # measured without its not-yet-complete periods: valid for this cutoff only
            changed = (
                k in self.reverify
                and k in self.entries
                and canonical(self.entries[k][0]) != canonical(metrics)
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        if k in self.reverify and k in self.entries:
            self.counts["reverified"] += 1
            if changed:
                self.suspicious = (
                    k  # a reused result would have differed: trust nothing cached
                )
                self.entries = {}
                return
        self.recorded[k] = [metrics, through, self.today.isoformat()]
        self.counts["recorded"] += 1
        if time.monotonic() - self.last_flush > FLUSH_SECONDS:
            self.flush()

    def flush(self, *, final=False):
        """Never fails the audit: an unwritable cache (full disk) only loses reuse."""
        if not self.recorded and not final:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with (self.directory / ".lock").open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                merged = {} if self.suspicious else self._read()
                merged.update(self.recorded)
                size = len(merged)
                if final and not self.suspicious:
                    merged = {k: e for k, e in merged.items() if k in self.used}
                for stale in self.directory.glob(
                    "index.json.gz.*"
                ):  # left by a killed write
                    try:
                        if stale.stat().st_mtime < time.time() - 3600:
                            stale.unlink()
                    except OSError:
                        pass
                if self.recorded or self.suspicious or len(merged) != size:
                    atomic_write_bytes(
                        self.directory / "index.json.gz",
                        gzip.compress(
                            canonical(
                                dict(
                                    format=FORMAT,
                                    fingerprint=self.version,
                                    entries=merged,
                                )
                            ),
                            compresslevel=6,
                            mtime=0,
                        ),
                    )
        except OSError as exc:
            self.write_error = str(exc)
        if not self.suspicious:
            self.entries.update(self.recorded)
        self.recorded = {}
        self.last_flush = time.monotonic()

    def report(self):
        return dict(
            self.counts,
            reverify_due=len(self.reverify),
            reverify_overdue=self.overdue,
            mismatch=self.suspicious,
            write_error=self.write_error,
            verify_days=VERIFY_DAYS,
            verify_budget=VERIFY_BUDGET,
        )
