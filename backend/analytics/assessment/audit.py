"""Full numeric history and current-window audit of existing normalized datasets."""

import collections
import csv
import io
import json
from datetime import date, timedelta
from pathlib import Path
from backend.analytics.assessment.calculations import finite, period_end, window_slots
from backend.analytics.assessment.data import Histories, catalog, energy_ref
from backend.storage.path_io import atomic_write_bytes
from backend.common.paths import ROOT


def previous_period(day, frequency):
    if frequency in ("monthly", "quarterly", "annual"):
        step = {"monthly": 1, "quarterly": 3, "annual": 12}[frequency]
        y, m = divmod(day.year * 12 + day.month - 1 - step, 12)
        return day.replace(year=y, month=m + 1, day=1)
    return day - timedelta(days=7 if frequency == "weekly" else 1)


def span_slots(first, last, frequency):
    if first is None or last is None:
        return 0
    a, b = date.fromisoformat(first[:10]), date.fromisoformat(last[:10])
    if frequency in ("monthly", "quarterly", "annual"):
        return ((b.year - a.year) * 12 + b.month - a.month) // {
            "monthly": 1,
            "quarterly": 3,
            "annual": 12,
        }[frequency] + 1
    return (b - a).days // (7 if frequency == "weekly" else 1) + 1


def history_metrics(points, frequency, as_of):
    completed = [p for p in points if period_end(p["date"], frequency) <= as_of]
    unique = {p["date"]: p for p in completed}
    numeric = {d: p for d, p in unique.items() if finite(p.get("value"))}
    latest = max(numeric, default=None)
    first, last = min(unique, default=None), max(unique, default=None)
    expected = span_slots(first, last, frequency)
    window = 8 if frequency == "weekly" else 14 if frequency == "daily" else 2
    cursor = date.fromisoformat(last[:10]) if last else None
    slots = []
    if cursor is not None and frequency == "weekly":
        slots = window_slots(cursor.isoformat(), frequency, window, unique)
    for _ in range(window if not slots else 0):
        if cursor is None:
            break
        slots.append(cursor.isoformat())
        cursor = previous_period(cursor, frequency)
    recent_numeric = sum(d in numeric for d in slots)
    return dict(
        first=first,
        last_period=last,
        latest_numeric=latest,
        observations=len(completed),
        numeric_observations=len(numeric),
        null_or_invalid_observations=len(unique) - len(numeric),
        duplicate_periods=len(completed) - len(unique),
        expected_history_slots=expected,
        missing_history_slots=max(0, expected - len(unique)),
        historical_numeric_coverage=min(1, len(numeric) / expected) if expected else 0,
        recent_expected_slots=window,
        recent_numeric_slots=recent_numeric,
        recent_completeness=recent_numeric / window,
        latest_value=numeric[latest]["value"] if latest else None,
    )


def _digest(value):
    import hashlib

    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def write_reports(root, result, rows):
    """Optional exports: the audit summary and every per-series row (reports/oil_market_data_audit.json/.csv)."""
    out = Path(root) / "reports"
    out.mkdir(exist_ok=True)
    atomic_write_bytes(
        out / "oil_market_data_audit.json",
        json.dumps(result, indent=2, allow_nan=False).encode(),
    )
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]) if rows else ["id"])
    writer.writeheader()
    writer.writerows(rows)
    atomic_write_bytes(out / "oil_market_data_audit.csv", buffer.getvalue().encode())


def rows_of(root, ref):
    """The per-series audit rows an assessment referenced (``assessment-audit`` reference), recalculated at its
    energy generation and cutoff from every history (no cache) and verified against the recorded SHA-256."""
    import contextlib

    with contextlib.redirect_stdout(io.StringIO()):
        _, result, rows = audit(
            root,
            date.fromisoformat(ref["as_of"]),
            cache=False,
            generation=ref["generation"],
            with_rows=True,
        )
    if _digest(rows) != ref["sha256"]:
        raise ValueError(
            f"audit rows at generation {ref['generation']} ({ref['as_of']}) do not reproduce {ref['sha256']}"
        )
    return rows


def relevant(s):
    return s.get("commodity") in ("oil", "weather") or s.get("metric") in (
        "flights",
        "positioning",
        "open_interest",
        "shipping_activity",
        "port_activity",
    )


def audit(
    root,
    as_of,
    *,
    histories=None,
    progress=False,
    cache=None,
    export=False,
    generation=None,
    keep=None,
    with_rows=False,
):
    """``export``: also write reports/oil_market_data_audit.{json,csv} (optional exports; nothing reads them back).
    ``generation``: audit that published energy generation (default: the latest). ``keep``: predicate over catalog items whose
    loaded histories the caller reads again (kept in memory by ``histories``).
    ``cache``: None reuses metrics of unchanged verified histories (assessment/audit_cache.py) unless
    ASSESSMENT_AUDIT_CACHE=0; False always loads and measures every history."""
    import os
    from backend.analytics.assessment.audit_cache import MetricsCache

    root = Path(root)
    value = catalog(root, generation)
    histories = histories or Histories(root)
    if cache is None:
        cache = os.environ.get("ASSESSMENT_AUDIT_CACHE", "1") != "0"
    if cache is True:
        cache = MetricsCache(root)
    rows = []
    candidates = [s for s in value["series"] if relevant(s)]
    reused = {}
    for s in candidates:
        try:
            reused[s["id"]] = cache.lookup(s, as_of) if cache else None
        except (OSError, ValueError, KeyError, TypeError):
            reused[s["id"]] = None
    if hasattr(
        histories, "prefetch"
    ):  # read the histories to measure in batches, in this order
        histories.prefetch(
            [s for s in candidates if reused[s["id"]] is None and s.get("sha256")],
            keep={s["id"] for s in value["series"] if keep(s)} if keep else None,
        )
    for i, s in enumerate(candidates):
        error = None
        try:
            metrics = reused[s["id"]]
            if metrics is None:
                points = histories.load(s)["points"]
                metrics = history_metrics(points, s["frequency"], as_of)
                if cache:
                    cache.record(s, points, metrics, period_end, as_of)
            verified = True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            error = str(exc)
            metrics = history_metrics([], s["frequency"], as_of)
            verified = False
        latest = metrics["latest_numeric"]
        age = (as_of - period_end(latest, s["frequency"])).days if latest else None
        threshold = s.get("stale_after_days", 120)
        status = "missing" if age is None else "stale" if age > threshold else "fresh"
        completeness = (
            "unavailable"
            if not verified
            else "empty"
            if not metrics["observations"]
            else "complete"
            if metrics["recent_completeness"] == 1 and not metrics["duplicate_periods"]
            else "partial"
        )
        rows.append(
            dict(
                id=s["id"],
                source=s["source"],
                dataset=s.get("dataset", "unknown"),
                source_series_id=s.get("source_series_id"),
                input_sha256=s.get("sha256"),
                input_file=energy_ref(s)["file"] if s.get("sha256") else None,
                scope=s.get("scope"),
                title=s["title"],
                country=s.get("country"),
                metric=s["metric"],
                product=s["product"],
                frequency=s["frequency"],
                unit=s["unit"],
                **metrics,
                age_days=age,
                stale_after_days=threshold,
                freshness=status,
                sync_status=s.get("sync_status"),
                verified=verified,
                completeness=completeness,
                usable_recent=bool(
                    verified
                    and status == "fresh"
                    and completeness == "complete"
                    and s["frequency"] in ("daily", "weekly", "monthly")
                ),
                error=error,
            )
        )
        if progress and (i + 1) % 500 == 0:
            print(f"AUDIT {i + 1}/{len(candidates)} normalized histories", flush=True)
    if cache:
        cache.flush(final=True)
        print("AUDIT CACHE " + json.dumps(cache.report(), sort_keys=True), flush=True)
    groups = collections.defaultdict(list)
    for row in rows:
        groups[(row["source"], row["dataset"])].append(row)

    def summarize(source, group, dataset=None):
        result = dict(
            source=source,
            series=len(group),
            freshness=dict(collections.Counter(r["freshness"] for r in group)),
            completeness=dict(collections.Counter(r["completeness"] for r in group)),
            verified_series=sum(r["verified"] for r in group),
            usable_recent=sum(r["usable_recent"] for r in group),
            numeric_observations=sum(r["numeric_observations"] for r in group),
            null_or_invalid_observations=sum(
                r["null_or_invalid_observations"] for r in group
            ),
            missing_history_slots=sum(r["missing_history_slots"] for r in group),
            first=min((r["first"] for r in group if r["first"]), default=None),
            latest=max(
                (r["latest_numeric"] for r in group if r["latest_numeric"]),
                default=None,
            ),
            failed_sync=sum(r["sync_status"] != "ok" for r in group),
        )
        if dataset is not None:
            result["dataset"] = dataset
        return result

    sources = [
        summarize(source, [r for r in rows if r["source"] == source])
        for source in sorted({r["source"] for r in rows})
    ]
    result = dict(
        as_of=as_of.isoformat(),
        catalog_published_at=value.get("published_at"),
        sources=sources,
        datasets=[
            summarize(source, group, dataset)
            for (source, dataset), group in sorted(groups.items())
        ],
        audited_series=len(rows),
        audit_errors=[dict(id=r["id"], error=r["error"]) for r in rows if r["error"]],
        note=(
            "All relevant normalized histories are checksum verified (or read from a checksum-verified "
            "cache of a previously verified immutable source). Numeric/null counts and cadence gaps "
            "cover the full completed reported span; recent completeness covers 8 weekly, 14 daily or 2 "
            "monthly slots. Bounds do not imply complete geographic coverage. Observation age uses "
            "period end, never retrieval time. Annual data is structural context, not a daily vote."
        ),
    )
    # The per-series rows and the input map are not frozen: both are functions of the pinned energy generation (its
    # metadata, fingerprints and revision cutoffs, immutable in fundamentals.duckdb) and the cutoff date. They are
    # referenced by generation and SHA-256 of their canonical JSON; reproduce() rebuilds and verifies them.
    by_id = {s["id"]: s for s in value["series"]}
    refs = {r["id"]: energy_ref(by_id[r["id"]]) for r in rows if r["verified"]}
    generation = value.get("generation")
    result["per_series_ref"] = dict(
        directory="assessment-audit",
        file=f"assessment-audit/{generation}/{as_of.isoformat()}",
        generation=generation,
        as_of=as_of.isoformat(),
        count=len(rows),
        sha256=_digest(rows),
    )
    result["source_manifest_ref"] = dict(
        directory="energy-db-set",
        file=f"energy-db-set/{generation}/audit",
        generation=generation,
        count=len(refs),
        sha256=_digest(refs),
    )
    if export:
        write_reports(root, result, rows)
    return (value, result, rows) if with_rows else (value, result)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--as-of", default=date.today().isoformat())
    args = parser.parse_args()
    _, result = audit(ROOT, date.fromisoformat(args.as_of), progress=True, export=True)
    print(
        json.dumps(
            {"audited_series": result["audited_series"], "sources": result["sources"]},
            indent=2,
        )
    )
