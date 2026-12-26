"""Derived information of one energy series, computed from its current revisions (formerly the body of
energy/publish.py's per-series loop, which also wrote it to a content-addressed JSON object).

``derive(record, rows, warnings, context)`` returns the series' catalog item and the parts of its history payload.
Nothing here reads or writes storage: the publication (energy/generation.py) feeds it rows and stores the result in
``energy_series_derived``; the reader (energy/catalog.py) rebuilds the history payload from the same parts and the
observations at the generation's revision cutoff.

``history_sha256`` is the SHA-256 of ``dump({meta, points, warnings[, aviation_indicators][, drilling_monthly]})``:
byte for byte what the legacy object ``data/energy/objects/<sha256>.json`` contained, so a series unchanged since
the last legacy publication keeps its fingerprint (assessment caches, comparison tests).
"""

from collections import Counter
from datetime import date, timedelta
import hashlib
import json

from backend.common.release_schedule import release_status
from backend.markets.macro_market.publisher_vintages import CATALOG_SOURCES

from .analytics import summary, comparable_key
from .quality import check_series, provenance, values_digest
from .store import dump

DERIVATION_VERSION = "2026-12-08.1"
VOLATILE_METADATA = ("dataset_updated_at", "retrieved_at")
# Catalog-item fields kept out of the history payload (legacy stable_meta), and the run-derived ones the reader takes
# from sync_runs at the generation's cutoff instead of storing them in every row (they change on every run).
STATUS_FIELDS = (
    "last_success_at",
    "last_upstream_success_at",
    "sync_status",
    "upstream_fetch_status",
    "normalization_status",
    "cached_fallback",
    "gie_status",
    "quality",
    "provenance",
)
RUN_FIELDS = ("last_success_at", "last_upstream_success_at", "sync_status")
COT_SOURCES = ("CFTC", "ICE")
POINT_COLUMNS = (
    "period",
    "value",
    "original_value",
    "original_unit",
    "conversion",
    "id",
    "recorded_at",
    "source_updated_at",
    "raw_sha256",
    "metadata",
)


def point(row):
    """One history point from an observation_revisions row (as the legacy object stored it)."""
    return dict(
        date=row["period"],
        value=row["value"],
        original_value=row["original_value"],
        original_unit=row["original_unit"],
        conversion=json.loads(row["conversion"]),
        revision_id=row["id"],
        recorded_at=row["recorded_at"],
        source_updated_at=row["source_updated_at"],
        raw_sha256=row["raw_sha256"],
        metadata=json.loads(row["metadata"]),
    )


def history_payload(stable_meta, points, warnings, extras):
    return dict(meta=stable_meta, points=points, warnings=warnings, **(extras or {}))


def history_bytes(stable_meta, points, warnings, extras):
    return dump(history_payload(stable_meta, points, warnings, extras)).encode()


def stable_meta(item):
    """The history payload's meta: the catalog item without status/quality fields, volatile metadata stamps and the
    Comtrade trade tail (added to the catalog item after the object was written)."""
    meta = {
        k: v
        for k, v in item.items()
        if k not in STATUS_FIELDS
        and k not in ("trade_points", "file", "sha256", "preferred")
    }
    if isinstance(meta.get("metadata"), dict):
        meta["metadata"] = {
            k: v for k, v in meta["metadata"].items() if k not in VOLATILE_METADATA
        }
    return meta


class Context:
    """Per-publication inputs shared by every series: runs, vintages, collector state files."""

    def __init__(self, root, runs, vintages, today=None, utc_today=None):
        from datetime import datetime, timezone
        from pathlib import Path

        self.root = Path(root)
        self.runs = {(r["source"], r["dataset"]): r for r in runs}
        self.vintages = vintages
        self.today = today or date.today()  # GIE bounds: local day (as before)
        self.utc_today = (
            utc_today or datetime.now(timezone.utc).date()
        )  # quality future-period check (as before)
        read = lambda name: (
            json.loads((self.root / name).read_text())
            if (self.root / name).exists()
            else {}
        )
        self.gie_state = read("state/gie_sync.json")
        self.activity_state = read("state/aviation_activity.json")
        self._fetch = {}

    def fetch_health(self, source):
        if source not in self._fetch:
            from .cot_health import fetch_health

            self._fetch[source] = fetch_health(self.root, source)
        return self._fetch[source]


def derive(record, rows, warning_rows, context):
    """(item, stable_meta, warnings, extras, values_sha256, history_sha256) for one series, or None without rows.

    ``record``: the series row (series.* plus dataset); ``rows``: its current observation_revisions rows ordered by
    period, each with ``_superseded_value``/``_superseded_deleted`` of the revision it superseded; ``warning_rows``:
    validation warnings of the series (any run; filtered to the dataset's last successful run here)."""
    if not rows:
        return None
    meta = json.loads(record["definition"])
    points = [point(r) for r in rows]
    run = context.runs[(record["source"], record["dataset"])]
    warnings = [
        dict(period=w["period"], code=w["code"], detail=w["detail"])
        for w in warning_rows
        if w["run_id"] == run["last_success_run_id"]
    ]
    meta.update(
        dataset=record["dataset"],
        first_date=points[0]["date"],
        last_period=points[-1]["date"],
        observations=len(points),
        summary=summary(
            points, meta["frequency"], cot=record["source"] in ("CFTC", "CFTC TFF")
        ),
        last_success_at=run["last_success_at"],
        last_upstream_success_at=run["last_upstream_success_at"],
        sync_status=run["status"],
        warning_counts=dict(Counter(w["code"] for w in warnings)),
    )
    if meta["summary"] and (schedule := meta["metadata"].get("release_schedule")):
        next_release = release_status(schedule, meta["summary"]["latest_date"])
        meta.update(
            next_release_expected_at=next_release["expected_at"],
            next_release_overdue_at=next_release["overdue_at"],
        )
    # Read-only quality layer: derived from current revisions, never written back.
    revisions = [
        (r["period"], r["value"], r["_superseded_value"])
        for r in rows
        if r["supersedes"]
        and r["_superseded_deleted"] is not None
        and not r["_superseded_deleted"]
    ]
    vintage_id = (
        "macro:" + record["source_series_id"]
        if record["source"] in CATALOG_SOURCES
        else record["id"]
    )
    vintages = context.vintages.get(vintage_id, 0)
    if record["source"] in CATALOG_SOURCES:
        meta["publisher_vintage_records"] = vintages
    meta.update(
        quality=check_series(
            meta, points, revisions=revisions, today=context.utc_today.isoformat()
        ),
        provenance=provenance(
            meta, points, revised_periods=len(revisions), vintages=vintages
        ),
    )
    values = values_digest(points)
    if meta["commodity"] == "oil" and meta["metric"] in (
        "stocks",
        "stock_adjustment",
        "stock_change",
    ):
        numeric = [p for p in points if p["value"] is not None]
        meta.update(
            first_numeric_date=numeric[0]["date"] if numeric else None,
            numeric_observations=len(numeric),
        )
    if meta["source"] in COT_SOURCES:
        health = context.fetch_health(meta["source"])
        meta.update(
            upstream_fetch_status=health["status"],
            last_upstream_success_at=health.get("last_success_at"),
            normalization_status="skipped"
            if "normalization skipped" in (run["detail"] or "")
            else run["status"],
            cached_fallback=health["status"] != "ok" or run["status"] != "ok",
            sync_status="error"
            if health["status"] in ("error", "running")
            else run["status"],
        )
    if meta["source"] in ("GIE AGSI", "GIE ALSI"):
        from backend.collectors.gie.sync import bounds, ranges, merge_ranges

        item = context.gie_state.get("files", {}).get(record["dataset"], {})
        ent = meta["metadata"]
        beginning, end = bounds(ent, (context.today - timedelta(days=1)).isoformat())
        covered = merge_ranges(ranges(item, beginning))
        expected = sum(
            max(
                0,
                (
                    date.fromisoformat(min(b, end))
                    - date.fromisoformat(max(a, beginning))
                ).days
                + 1,
            )
            for a, b in covered
        )
        total = max(
            0, (date.fromisoformat(end) - date.fromisoformat(beginning)).days + 1
        )
        meta["gie_status"] = dict(
            source_updated_at=points[-1]["source_updated_at"],
            source_updated_at_timezone="As supplied by GIE; timezone unspecified unless an offset is present",
            requested_history_pct=round(100 * min(expected, total) / total, 2)
            if total
            else 100,
            requested_days=expected,
            historical_range_days=total,
            missing_dates_in_collected_windows=max(
                0,
                expected
                - sum(any(a <= p["date"] <= b for a, b in covered) for p in points),
            ),
            null_observations=sum(p["value"] is None for p in points),
            platform_progress=context.gie_state.get("progress", {}).get(
                ent["platform"]
            ),
        )
    if meta["source"] == "ENTSOG":
        from backend.collectors.entsog.adapter import flow_summary

        meta["pipeline_summary"] = flow_summary(points)
    extras = {}
    if meta["source"] == "BakerHughes" and meta["frequency"] == "weekly":
        from backend.markets.energy.drilling import weekly_months, monthly_change

        months = weekly_months(points)
        extras["drilling_monthly"] = dict(
            points=months,
            mom=monthly_change(months),
            yoy=monthly_change(months, 12),
            methodology="Arithmetic mean of numeric weekly reports assigned to the Friday of their ISO week; actual source dates retained. Complete requires all slots and an ended month. Partial changes use matched leading weeks; gaps return unavailable.",
        )
    if meta["product"] == "aviation" and meta["metric"] == "flights":
        from backend.collectors.aviation.indicators import indicators
        from backend.markets.energy.models import Observation
        from backend.markets.energy.time import shift

        aviation = indicators(
            [
                Observation(p["date"], p["value"], p["value"], meta["unit"], {})
                for p in points
            ],
            meta["frequency"],
        )
        if aviation:
            extras["aviation_indicators"] = aviation
        expected, period = 0, points[0]["date"]
        while period <= points[-1]["date"]:
            expected += 1
            period = shift(period, meta["frequency"])
        meta["aviation_coverage"] = {
            "numeric_observations": sum(p["value"] is not None for p in points),
            "total_observations": len(points),
            "expected_periods": expected,
            "geography": meta.get("facility")
            or meta.get("country")
            or meta.get("region"),
            "global_daily": False,
        }
        activity_item = context.activity_state.get("files", {}).get(
            record["dataset"], {}
        )
        if activity_item.get("source") == meta["source"]:
            meta["aviation_coverage"]["collection_status"] = activity_item.get("status")
    stable = stable_meta(meta)
    history_sha = hashlib.sha256(
        history_bytes(stable, points, warnings, extras)
    ).hexdigest()
    if meta["source"] == "UN Comtrade":
        meta["trade_points"] = [
            dict(
                date=p["date"],
                value=p["value"],
                metadata={"value_status": p["metadata"].get("value_status")},
            )
            for p in points[-2:]
        ]
    return dict(
        item=meta,
        stable_meta=stable,
        warnings=warnings,
        extras=extras,
        values_sha256=values,
        history_sha256=history_sha,
        max_revision_id=max(r["id"] for r in rows),
        points=points,
    )


def stored_item(item):
    """The catalog item as stored: run-derived sync fields are left out (the reader adds them from sync_runs at the
    generation's cutoff), except the CFTC/ICE overrides that come from the fetch health, not the run."""
    keep = (
        ("last_upstream_success_at", "sync_status")
        if item["source"] in COT_SOURCES
        else ()
    )
    return {k: v for k, v in item.items() if k not in RUN_FIELDS or k in keep}


def comparable(item):
    return dump(list(comparable_key(item)))
