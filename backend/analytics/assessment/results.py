"""Saved results of unchanged histories, and the points where a long assessment hands over the memory-heavy slot.

``calculate`` depends on the cutoff through the points that are complete by then, and through the age and freshness of
the latest one. Once every point is complete a later cutoff changes only ``age_days``, until the age passes
``stale_after_days``. A result measured from a complete history is therefore reused with its age moved forward, and
recalculated when its freshness would change. Everything taken from the catalog (status, titles, last success) comes
from the current catalog in every run.

The entries are also the checkpoint of an interrupted run: they are written every few minutes and before a yield, so the
next run continues with the histories still missing. As in ``audit_cache`` the oldest entries are measured again from
the source in every run, and one difference discards all of them.
"""

import hashlib
import inspect
import json
import time
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from time import perf_counter

from backend.analytics.assessment import audit, calculations, cohorts, data
from backend.analytics.assessment.audit_cache import (
    VERIFY_BUDGET,
    VERIFY_DAYS,
    MetricsCache,
    canonical,
)
from backend.common.heavy_slot import collector_waiting

FORMAT = "oil-market-results-v1"
# Fields of a calculated row that describe the series now, not its measurements.
CATALOG_FIELDS = (
    "id",
    "title",
    "source",
    "source_series_id",
    "product",
    "metric",
    "scope",
    "last_success_at",
    "last_upstream_success_at",
    "country",
    "unit",
    "frequency",
    "rule",
    "family",
    "role",
    "chart",
    "input_sha256",
    "sync_status",
    "cached_fallback",
    "definition",
    "original_unit",
    "conversion",
)
YIELD_AFTER_SECONDS = 10 * 60


class AssessmentYielded(Exception):
    """Saved its progress and stopped so that a waiting collector or publication can run."""


class YieldPoint:
    """Raises AssessmentYielded at a safe point. Only after this run saved new results: a run that merely repeats saved
    work is allowed to finish, so every turn makes progress and the assessment always completes."""

    def __init__(self, waiting=collector_waiting, after=YIELD_AFTER_SECONDS):
        self.waiting, self.after = waiting, after
        self.started = self.checked = perf_counter()

    def check(self, new_results, save):
        now = perf_counter()
        if not new_results or now - self.started < self.after or now - self.checked < 5:
            return
        self.checked = now
        if self.waiting():
            save()
            raise AssessmentYielded


def fingerprint():
    folder = Path(__file__).parent
    parts = [FORMAT, calculations.VERSION]
    parts += [inspect.getsource(m) for m in (calculations, cohorts, data, audit)]
    parts += [
        (folder / name).read_text(encoding="utf-8")
        for name in ("results.py", "fundamentals.py", "trade.py", "auxiliary.py")
    ]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def result_key(identity, sha256, *dependencies):
    """Everything a result depends on besides the cutoff: the content SHA-256 and the settings used to measure it."""
    digest = hashlib.sha256(canonical(dependencies)).hexdigest()[:16]
    return f"{identity}|{sha256}|{digest}"


@cache
def calculation_note():
    """The constant explanation ``calculate`` adds to every measured row; not worth storing in each entry."""
    meta = dict(
        id="", title="", source="", unit="", frequency="monthly", role="context"
    )
    point = dict(date="2000-01-01", value=1)
    return calculations.calculate(meta, [point], date(2000, 2, 1))["calculation"]


def measurements(row):
    kept = {k: v for k, v in row.items() if k not in CATALOG_FIELDS}
    if kept.get("calculation") == calculation_note():
        kept["calculation"] = None
    return kept


def restored(current, saved):
    """The row of an unchanged history: ``current`` catalog fields with the ``saved`` measurements."""
    row = dict(current, **saved)
    if "calculation" in saved and saved["calculation"] is None:
        row["calculation"] = calculation_note()
    return row


def aged(row, days):
    """``row`` measured ``days`` later, or None when its freshness (hence eligibility and reason) changes."""
    if not days or row.get("age_days") is None:
        return row
    age = row["age_days"] + days
    if ("stale" if age > row["stale_after_days"] else "fresh") != row["freshness"]:
        return None
    return dict(row, age_days=age)


class ResultCache(MetricsCache):
    """{key: [JSON of the saved value, cutoff it was measured at, day it was measured]} of one kind of result."""

    def __init__(self, root, kind, *, today=None):
        self.directory = Path(root) / "state/oil_market_result_cache" / kind
        self.today = today or date.today()
        self.version = fingerprint()
        self.entries = self._read()
        self.recorded = {}
        self.used = set()
        self.suspicious = None
        self.write_error = None
        self.last_flush = time.monotonic()
        self.counts = dict(reused=0, recorded=0, reverified=0)
        horizon = (self.today - timedelta(days=VERIFY_DAYS)).isoformat()
        due = sorted((e[2], k) for k, e in self.entries.items() if e[2] <= horizon)
        self.reverify = {k for _, k in due[:VERIFY_BUDGET]}
        self.overdue = max(0, len(due) - VERIFY_BUDGET)

    def find(self, key, as_of):
        """(saved value, days since it was measured), or None when it has to be measured."""
        self.used.add(key)
        entry = None if self.suspicious else self.entries.get(key)
        if entry is None or key in self.reverify:
            return None
        days = (as_of - date.fromisoformat(entry[1])).days
        return (json.loads(entry[0]), days) if days >= 0 else None

    def save(self, key, value, as_of, ages=lambda value, days: value):
        """Keep a value measured from a complete history. ``ages`` moves an older saved value to this cutoff, to
        compare the two when the entry is due for verification."""
        self.used.add(key)
        if self.suspicious:
            return
        old = self.entries.get(key)
        if key in self.reverify and old:
            self.counts["reverified"] += 1
            days = (as_of - date.fromisoformat(old[1])).days
            moved = ages(json.loads(old[0]), days) if days >= 0 else None
            if moved is not None and canonical(moved) != canonical(value):
                self.suspicious = key
                self.entries = {}
                return
        self.recorded[key] = [
            canonical(value).decode(),
            as_of.isoformat(),
            self.today.isoformat(),
        ]
        self.counts["recorded"] += 1
        if time.monotonic() - self.last_flush > 300:
            self.flush()
