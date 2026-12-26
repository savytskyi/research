"""Read-only audit of registered providers and retained presentation evidence.

Collection, freshness and completeness are independent dimensions. Publication
timestamps and file mtimes are never treated as evidence of an upstream fetch.
Unknown historical boundaries are reported as unknown, never as complete.
"""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from backend.common.common import atomic_write_json
from backend.common.data_providers import health_credentials
from backend.common.json_rows import json_array_rows as json_array_rows
from backend.common.redaction import redact_sensitive_text
from backend.storage.path_io import data_exists, read_data_rows

from .health_evidence import (
    ArchiveChecksums as ArchiveChecksums,
    archive_progress as archive_progress,
    calendar_periods as calendar_periods,
    event_outputs as event_outputs,
    freshness as freshness,
    macro_dataset_health as macro_dataset_health,
    prepared_tables as prepared_tables,
    published_catalog as published_catalog,
    read as read,
    trade_partitions as trade_partitions,
    vintage_dataset_health as vintage_dataset_health,
)
from .health_provider_state import (
    PREPARED_OUTPUTS as PREPARED_OUTPUTS,
    PROVIDER_STATE_FILES as PROVIDER_STATE_FILES,
    State as State,
)
from .health_provider_state import (
    _macro_provider_state,
    _merge_component_manifests,
    _provider_access,
    _read_prepared_output,
    _read_provider_state,
    _state_path,
)


def inventory(root):
    from backend.collectors.asian_oil.sources import SOURCES as asian
    from backend.collectors.aviation.activity import LOADERS
    from backend.collectors.monitoring.registry import SOURCE_PIPELINES as fast
    from backend.collectors.official_production.sync import SOURCES as official
    from backend.markets.energy.adapters import datasets
    from backend.markets.energy.registry import SOURCE_PIPELINES as energy

    registered = defaultdict(set)
    try:
        configured_datasets = datasets(root)
    except (OSError, ValueError, KeyError, TypeError):
        configured_datasets = []  # Registry and retained catalog still enumerate providers.
    for dataset in configured_datasets:
        registered[dataset.source].update(dataset.dependencies)
    for pipeline in (*energy, *fast):
        registered[pipeline.source].update((pipeline.collect, pipeline.validate))
    from backend.collectors.monitoring.notices import URLS as notices

    for source in notices:
        registered[source].update(
            ("fast/collect_official_notices.py", "fast/validate_official_notices.py")
        )
    for cfg in asian.values():
        registered[cfg["source"]].add("asian_oil/sync.py")
    for source, _ in official.values():
        registered[source].add("official_production/sync.py")
    for source in LOADERS:
        registered[source].add("aviation/activity_sync.py")
    for source, step in {
        "STEO": "steo/sync.py",
        "Petroleum trade": "petroleum_trade/sync.py",
        "Market context": "market_context/sync.py",
        "Pricing": "pricing/sync.py",
        "Tanker activity": "tanker_activity/sync.py",
    }.items():
        registered[source].add(step)
    registered["Census"].add("petroleum_trade/sync.py")
    registered["Comext"].add("petroleum_trade/sync.py")
    registered["AISStream"].add("tanker_activity/stream.py")
    registered["Macro publisher vintages"].add(
        "macro_market/sync_publisher_vintages.py"
    )
    for source, script in {
        "JODI": "jodi/01_sync_primary.py",
        "EIA": "eia/90_sync_all_eia.py",
        "CFTC": "cftc/40_sync_disaggregated.py",
        "ICE": "cftc/42_brent_ice.py",
        "Mysteel": "mysteel/90_sync_all_mysteel.py",
        "GACC": "gacc/90_sync_all_gacc.py",
    }.items():
        registered[source].add(script)
    return registered


PRIMARY_EVENT_TABLES = {
    "aramco": {"official_events"},
    "copernicus": {"satellite_observations"},
    "flare_context": {"observations"},
    "firms": {"observations"},
    "gdacs": {"observations"},
    "portwatch": {"port_activity_daily"},
    "gfw_shipping": {"revisions"},
    "gfw": {"vessel_activity", "sar_observations", "vessel_events"},
}


TRADE_PROVIDERS = {"Census", "Comext", "Petroleum trade"}
from backend.markets.macro_market.us_data import RELEASES as US_MACRO_RELEASES

MACRO_DATASET_PROVIDERS = {
    "FRED",
    "World Bank",
    "Eurostat",
    "BIS",
    "ECB",
    "OECD",
    "IMF",
    "CFTC TFF",
    *(source for source, _ in US_MACRO_RELEASES.values()),
}
SHARED_COLLECTORS = {
    "asian_oil/sync.py",
    "official_production/sync.py",
    "aviation/activity_sync.py",
    "gie/sync.py",
    "macro_market/sync.py",
}


def _latest_warnings(root: Path) -> dict:
    warnings = defaultdict(list)
    from .publication_snapshot import successful_run_id
    from .db import Database

    catalog_db = Database(root)
    if catalog_db.exists():  # energy catalog, fundamentals.duckdb
        # The report scans warning history. Use the batch memory limit on a
        # separate read-only analytics connection.
        with catalog_db.storage.analytics([catalog_db.name], heavy=True) as con:
            catalog = '"' + catalog_db.name.replace('"', '""') + '"'
            winner = successful_run_id(con, f"{catalog}.main.sync_runs")
            rows = con.execute(f"""SELECT w.series_id,w.period,w.code,w.detail
                FROM {catalog}.main.validation_warnings w
                WHERE w.run_id IN (SELECT {winner} FROM {catalog}.main.sync_runs
                  WHERE status='ok' AND input_sha256 IS NOT NULL GROUP BY source,dataset)
                  AND w.code IN ('missing_periods','missing_value') ORDER BY w.id""").fetchall()
            for sid, period, code, detail in rows:
                warnings[sid].append(dict(period=period, code=code, detail=detail))
    return warnings


class CollectionHealth(NamedTuple):
    raw_status: str | None
    status: str
    upstream: str | None
    error: Any
    detail: str | None
    failures: dict[str, int]


def _provider_collection(
    root: Path,
    source: str,
    scripts: set[str],
    state: State,
    prepared: State,
    items: list,
    sync_status: State,
    retries: dict[str, int],
    started: str | None,
    missing_keys: list[str],
    disabled_reason: str | None,
) -> CollectionHealth:
    codes = {
        script: retries.get(script, sync_status.get("steps", {}).get(script))
        for script in scripts
    }
    failures = {
        script: code
        for script, code in codes.items()
        if code not in (None, 0, 20, 21, 22)
    }
    if state.get("components") and source not in ("GIE", "Aviation activity"):
        # Shared collector exits describe sibling failures. Prefer this
        # provider's committed component health; validation failures remain.
        failures = {
            script: code
            for script, code in failures.items()
            if script not in SHARED_COLLECTORS
        }
    outcome = sync_status.get("providers", {}).get(source, {})
    outcome_state = outcome.get("state")
    raw_status = (
        "failed"
        if state.get("_read_error")
        else outcome_state
        if outcome_state and outcome_state != "success"
        else state.get("poll_status") or state.get("status") or outcome_state
    )
    if source in ("Census", "Comext") and raw_status in (
        "ok",
        "partial",
        "credentials_missing",
    ):
        failures = {}  # Sibling collector errors do not invalidate this partition's health.
    source_detail = state.get("detail") or outcome.get("reason")
    if disabled_reason is not None:
        source_detail = disabled_reason
    error = (
        state.get("_read_error")
        or state.get("errors")
        or state.get("failures")
        or state.get("error")
        or (
            source_detail
            if raw_status in ("failed", "error", "permission_required", "unavailable")
            else None
        )
    )
    upstream = _latest_upstream(source, state, items, raw_status)
    collection = _collection_status(
        root,
        source,
        raw_status,
        state,
        prepared,
        items,
        upstream,
        started,
        codes,
        failures,
        missing_keys,
        disabled_reason,
    )
    return CollectionHealth(
        raw_status, collection, upstream, error, source_detail, failures
    )


def _latest_upstream(
    source: str, state: State, items: list, raw_status: str | None
) -> str | None:
    upstream = max(
        (
            i.get("last_upstream_success_at")
            for i in items
            if i.get("last_upstream_success_at")
        ),
        default=None,
    )
    if source in ("GACC", "Mysteel"):
        upstream = state.get("last_upstream_success_at")
    elif state.get("last_success_at") or state.get("last_success"):
        recorded = state.get("last_success_at") or state.get("last_success")
        # A shared collector's components omit datasets that other collectors fetch, such as UK stocks.
        upstream = (
            max(upstream or "", recorded) if state.get("components") else recorded
        )
    elif source == "STEO":
        upstream = state.get("last_successful_poll_at")
    elif source == "OPEC" and raw_status == "ok":
        upstream = state.get("last_poll_at")
    elif source == "Pricing" and state.get("lastCollection", {}).get("status") == "ok":
        upstream = state["lastCollection"].get("finishedAt")
    return upstream


def _collection_status(
    root,
    source,
    raw_status,
    state,
    prepared,
    items,
    upstream,
    started,
    codes,
    failures,
    missing_keys,
    disabled_reason,
) -> str:
    if raw_status == "disabled" or disabled_reason is not None or 21 in codes.values():
        return "disabled"
    if missing_keys or raw_status == "permission_required" or 20 in codes.values():
        return "permission_required"
    if failures or raw_status in ("failed", "error", "running"):
        return "failed"
    if raw_status == "unavailable":
        return "unavailable"
    if raw_status == "partial" and (state.get("errors") or source == "Petroleum trade"):
        return "partial_collection"
    if upstream and started and upstream >= started:
        return "successful_upstream_collection"
    if raw_status == "partial":
        return "partial_collection"
    if (
        items
        or prepared
        or (source == "ALFRED" and upstream)
        or (root / f"data/clean/{source}/current.json").exists()
    ):
        return "cached_fallback"
    return "unknown"


def _series_health(
    items: list,
    warnings: dict,
    published: set,
    source: str,
    now: datetime,
) -> list:
    details = []
    for item in items:
        latest = item.get("latest_value_date")
        gaps = warnings[item["id"]]
        counts = item.get("warning_counts", {})
        values = dict(
            first=item.get("first_value_period"),
            last=item.get("last_value_period"),
            non_null_records=item.get("numeric_observations", 0),
        )
        completeness = (
            "incomplete"
            if gaps or counts.get("missing_periods") or counts.get("missing_value")
            else "unverified"
        )
        details.append(
            dict(
                series_id=item["id"],
                dataset=item.get("dataset"),
                first_observation=values["first"],
                latest_non_null_observation=latest,
                record_count=item.get("observations", 0),
                missing_periods=gaps,
                value_coverage=values,
                expected_periods=calendar_periods(
                    values["first"], values["last"], item["frequency"], source
                ),
                historical_completeness=completeness,
                freshness=freshness(
                    latest,
                    item.get("stale_after_days"),
                    now,
                    source,
                    item["frequency"],
                    item.get("source_series_id"),
                ),
                normalization_status=item.get("sync_status"),
                published=item["id"] in published,
            )
        )
    return details


def _event_evidence(
    root,
    source,
    state,
    prepared_path,
    prepared,
    started,
    raw_status,
    collection,
    upstream,
    error,
):
    """Keep earlier event tables available when later evidence fails verification."""
    event_tables = []
    try:
        event_tables = (
            trade_partitions(root, source)
            if source in ("Census", "Comext")
            else event_outputs(root, source)
        )
        if source == "Petroleum trade":
            event_tables = trade_partitions(root, "Census") + trade_partitions(
                root, "Comext"
            )
        if source == "Market context":
            for path in sorted((root / "data/clean/market_context").glob("*.json")):
                if path.name == "prepared.json":
                    continue
                data = read(path)
                dates = sorted(data.get("values", {}))
                if dates:
                    event_tables.append(
                        dict(
                            dataset=path.stem,
                            record_count=len(dates),
                            first_observation=dates[0],
                            latest_observation=dates[-1],
                            path=str(path.relative_to(root)),
                            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                            kind="official_context_input_dates_or_publication_vintages",
                        )
                    )
        if source == "ALFRED":
            event_tables = [
                dict(
                    dataset=p["source_series_id"],
                    record_count=p["vintage_records"],
                    first_observation=p.get("first_verified_observation"),
                    latest_observation=p.get("latest_verified_observation"),
                    path="fundamentals.duckdb:historical_vintages",
                    sha256=None,
                    kind="verified_vintage_intervals",
                )
                for p in state.get("components", [])
            ]
        if source == "Macro publisher vintages":
            event_tables = [
                dict(
                    dataset=p["source_dataset"],
                    record_count=p["records"],
                    first_observation=p["first_period"],
                    latest_observation=p["last_period"],
                    path="fundamentals.duckdb:historical_vintages",
                    sha256=None,
                    kind=f"publisher_edition_{p['time_precision']}",
                )
                for p in state.get("components", [])
            ]
        if source == "Gulf disruptions":
            disruptions_path = root / "data/clean/gulf/disruptions.json"
            if disruptions_path.is_file():
                raw = disruptions_path.read_bytes()
                payload = json.loads(raw)
                reports = payload.get("reports") or []
                dates = sorted(
                    day
                    for report in reports
                    if (
                        day := report.get("published_date") or report.get("report_date")
                    )
                )
                if reports:
                    event_tables = [
                        dict(
                            dataset="bsee_reports",
                            record_count=len(reports),
                            first_observation=dates[0] if dates else None,
                            latest_observation=dates[-1] if dates else None,
                            path="data/clean/gulf/disruptions.json",
                            sha256=hashlib.sha256(raw).hexdigest(),
                            kind="official_disruption_reports",
                        )
                    ]
        if prepared_path and prepared:
            event_tables.extend(prepared_tables(root, source, prepared, prepared_path))
        if source in TRADE_PROVIDERS:
            upstream = max(
                (
                    t["last_upstream_fetch"]
                    for t in event_tables
                    if t.get("last_upstream_fetch")
                ),
                default=None,
            )
            if (
                collection not in ("failed", "permission_required", "disabled")
                and not (source == "Petroleum trade" and raw_status == "partial")
                and upstream
                and started
                and upstream >= started
            ):
                collection = "successful_upstream_collection"
            elif event_tables and collection == "unknown":
                collection = "cached_fallback"
    except (OSError, ValueError, KeyError) as exc:
        collection = "failed"
        error = str(exc)
    return event_tables, collection, upstream, error


def _counted_event_tables(source: str, event_tables: list) -> list:
    if source == "portwatch_global":
        return [
            table
            for table in event_tables
            if table["dataset"].startswith(("series/ports/", "series/chokepoints/"))
        ]
    if source == "STEO":
        return [table for table in event_tables if table["record_count"]]
    primary_names = PRIMARY_EVENT_TABLES.get(source)
    if primary_names:
        return [
            table
            for table in event_tables
            if table["dataset"].split("/")[0] in primary_names
        ]
    return [table for table in event_tables if table["first_observation"]]


def _aggregate_freshness(total: int, stale: int, fresh: int, default: str) -> str:
    if total and stale == total:
        return "stale"
    if stale or 0 < fresh < total:
        return "mixed"
    if total and fresh == total:
        return "fresh"
    return default


RECORD_COUNT_BASES = {
    "STEO": "published outlook rows, including forecasts and repeated vintage history",
    "OPEC": "published outlook rows, including forecasts and repeated vintage history",
    "Pricing": "dated quote points",
    "Tanker activity": "raw retained AIS messages",
    "ALFRED": "verified ALFRED vintage intervals, including revisions",
    "portwatch_global": "base port/chokepoint daily rows, including source missing periods; derived groups excluded",
}


@dataclass(frozen=True)
class ReportInputs:
    """Catalog data and run metadata shared by the provider rows."""

    series: dict[str, list[State]]
    normalization_failures: dict[str, list[State]]
    warnings: dict[str, list[State]]
    published: set[str]
    credentials: dict[str, str | None]
    disabled_reasons: dict[str, str]
    sync_status: State
    retries: dict[str, int]
    started: str | None
    now: datetime


def _provider_row(
    root: Path, source: str, scripts: set[str], report: ReportInputs
) -> State:
    items = report.series[source]
    normalization_failures = report.normalization_failures[source]
    missing_keys = [
        key
        for key in health_credentials().get(source, ())
        if not report.credentials.get(key)
    ]
    disabled_reason = report.disabled_reasons.get(source)
    state = _read_provider_state(root, source)
    prepared_path, prepared, state = _read_prepared_output(
        root, source, disabled_reason is not None, state
    )
    state = _merge_component_manifests(root, source, state)
    state = _macro_provider_state(root, source, state)
    raw_status, collection, upstream, error, source_detail, failures = (
        _provider_collection(
            root,
            source,
            scripts,
            state,
            prepared,
            items,
            report.sync_status,
            report.retries,
            report.started,
            missing_keys,
            disabled_reason,
        )
    )
    details = _series_health(
        items, report.warnings, report.published, source, report.now
    )
    event_tables, collection, upstream, error = _event_evidence(
        root,
        source,
        state,
        prepared_path,
        prepared,
        report.started,
        raw_status,
        collection,
        upstream,
        error,
    )
    archives = archive_progress(root, source, report.now.year)
    if archives and archives["invalid_files"]:
        collection = "failed"
        error = "Raw archive checksum mismatch: " + ", ".join(archives["invalid_files"])
    counted_tables = _counted_event_tables(source, event_tables)
    stale_count = sum(d["freshness"] == "stale" for d in details)
    fresh_count = sum(d["freshness"] == "fresh" for d in details)
    incomplete_count = sum(
        d["historical_completeness"] == "incomplete" for d in details
    )
    # Collected: stored in the catalog and its latest ingestion did not fail (independent of publication).
    # Source coverage: numeric periods over calendar periods between first and last value.
    collected_count = sum(d["normalization_status"] != "error" for d in details)
    published_count = sum(d["published"] for d in details)
    # FRED mixes calendar-day policy rates and business-day quotes from
    # several publishers. A calendar-day denominator mislabels closures.
    gridded = [d for d in details if d["expected_periods"]] if source != "FRED" else []
    numeric_periods = sum(
        min(d["value_coverage"]["non_null_records"], d["expected_periods"])
        for d in gridded
    )
    expected_periods = sum(d["expected_periods"] for d in gridded)
    requested_start = (
        read(root / "config/entsog.json").get("start_date")
        if source == "ENTSOG"
        else None
    )
    leading_gaps = [
        dict(
            series_id=d["series_id"],
            start=requested_start,
            until=d["first_observation"],
            reason="Configured history precedes retained series; source inception/archives require verification",
        )
        for d in details
        if requested_start
        and d["first_observation"]
        and requested_start < d["first_observation"]
    ]
    backfill_pending = bool(
        raw_status in ("partial", "review_required")
        or prepared.get("uncollected_vintages")
        or state.get("archive_incomplete")
        or state.get("historical_failures")
        or any(
            p.get("remaining_windows", 0)
            for p in state.get("progress", {}).values()
            if isinstance(p, dict)
        )
        or (archives and archives["missing_files"])
    )
    if source == "ALFRED":
        dataset_rows = vintage_dataset_health(root, state, report.now)
        backfill_pending = any(not p["vintage_records"] for p in dataset_rows)
    else:
        dataset_rows = None
    if not error and failures:
        error = ", ".join(f"{script}: exit {code}" for script, code in failures.items())
    if missing_keys:
        error = "Missing credentials: " + ", ".join(missing_keys)
    if source in MACRO_DATASET_PROVIDERS:
        dataset_rows = macro_dataset_health(
            root, source, details, state.get("components", []), normalization_failures
        )
    if not error and normalization_failures:
        error = normalization_failures[0]["detail"]
    record_count_basis = "current normalized observations stored in fundamentals.duckdb, including source nulls"
    if not details:
        record_count_basis = RECORD_COUNT_BASES.get(
            source,
            "manifest observation/event ledgers, including revisions; auxiliary tables listed separately",
        )
    aggregate_freshness = _aggregate_freshness(
        len(details),
        stale_count,
        fresh_count,
        state.get("freshness_status", "unknown"),
    )
    if details:
        record_count = sum(d["record_count"] for d in details)
    else:
        record_count = state.get(
            "raw_record_count", sum(t["record_count"] for t in counted_tables)
        )
    first_observed = min(
        (d["first_observation"] for d in details if d["first_observation"]),
        default=None,
    )
    latest_series = max(
        (
            d["latest_non_null_observation"]
            for d in details
            if d["latest_non_null_observation"]
        ),
        default=None,
    )
    if first_observed is None:
        first_observed = min(
            (t["first_observation"] for t in event_tables if t["first_observation"]),
            default=None,
        )
    latest_event = (
        max(
            (t["latest_observation"] for t in event_tables if t["latest_observation"]),
            default=None,
        )
        if latest_series is None
        else None
    )
    last_observed = latest_series or latest_event
    latest = latest_series
    if latest is None:
        latest = state.get("latest_observation_at")
        if not details and latest_event is not None:
            latest = latest_event
    retained = bool(details or counted_tables)
    return dict(
        provider=source,
        registered_scripts=sorted(scripts),
        last_successful_upstream_fetch=upstream,
        latest_observation=latest,
        latest_upstream_observation=state.get("latest_observation_at"),
        historical_coverage=dict(
            first=first_observed,
            last=last_observed,
            completeness="incomplete" if incomplete_count else "unverified",
        ),
        missing_periods=gaps_sample(details),
        missing_period_count=sum(len(d["missing_periods"]) for d in details),
        requested_history_start=requested_start,
        missing_backfill_periods=leading_gaps,
        record_count=record_count,
        record_count_basis=record_count_basis,
        backfill_progress=dict(
            status="incomplete" if backfill_pending else "unverified",
            detail="Per-series observed coverage; no assertion of complete source history.",
            source_counts=state.get("counts"),
            archive_exhausted=state.get("archive_exhausted"),
        ),
        source_backfill_progress={
            key: state[key]
            for key in (
                "progress",
                "backfill",
                "archive_boundary",
                "archive_files_completed",
                "archive_files_quarantined",
                "retry_requests",
                "daily_sync",
                "components",
                "partitions",
                "planned_partitions",
                "requests",
                "awaiting_data_partitions",
                "archive_incomplete",
                "historical_failures",
            )
            if key in state
        },
        archive_backfill_progress=archives,
        current_status=collection,
        freshness_status=aggregate_freshness,
        retained_data_available=retained,
        failed_fetch_with_retained_data=collection == "failed" and retained,
        stale_series=stale_count,
        incomplete_series=incomplete_count,
        collected_series=collected_count,
        published_series=published_count,
        backfill_pending=backfill_pending,
        numeric_periods=numeric_periods,
        expected_periods=expected_periods,
        normalization_failures=normalization_failures,
        datasets=dataset_rows,
        error_reason=redact_sensitive_text(error) if error else None,
        source_detail=redact_sensitive_text(source_detail) if source_detail else None,
        auxiliary_source_health=state.get("sanctions"),
        missing_credentials=missing_keys,
        normalized_series=len(items),
        event_tables=event_tables,
        prepared_output=prepared_path if prepared else None,
        latest_source_vintage=prepared.get("latest") if prepared else None,
        source_freshness=state.get("freshness") or prepared.get("freshness"),
        prepared_limitations={
            key: prepared[key]
            for key in (
                "liveCurves",
                "archivalCutoff",
                "unavailable",
                "market_availability",
                "limitations",
            )
            if key in prepared
        },
        prepared_backfill=dict(
            discovered_count=prepared.get("discovered_count"),
            stored_vintages=len(prepared.get("vintages", [])),
            uncollected_vintages=prepared.get("uncollected_vintages"),
        )
        if prepared
        else None,
        source_health_file=_state_path(source),
        event_manifest_exists=(root / f"data/clean/{source}/current.json").exists(),
    )


def build_health_report(root, sync_status=None, *, now=None):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    sync_status = sync_status or read(root / "state/sync_status.json")
    started = sync_status.get("started_at")
    # Collection status comes from what fundamentals.duckdb stores (energy/coverage.py), never from a publication:
    # a missing or unfinished publication must not turn collected sources into no_data.
    from .coverage import catalog_coverage

    coverage = catalog_coverage(root) or dict(
        series=[], runs=[], watermarks=None, computed_at=None
    )
    publication = published_catalog(root)
    published = publication["series"] if publication else set()
    series = defaultdict(list)
    for item in coverage["series"]:
        series[item["source"]].append(item)
    registered = inventory(root)
    for source in series:
        registered[
            source
        ]  # Include retained providers even after configuration changes.
    warnings = _latest_warnings(root)
    credentials, disabled_reasons = _provider_access(root)
    retries = {r["step"]: r["exit"] for r in sync_status.get("post_run_retries", [])}
    normalization_failures = defaultdict(list)
    for run in coverage["runs"]:
        if run.get("status") == "error" and run.get("dataset") != "collection":
            normalization_failures[run.get("source")].append(
                dict(dataset=run.get("dataset"), detail=run.get("detail"))
            )
    inputs = ReportInputs(
        series=series,
        normalization_failures=normalization_failures,
        warnings=warnings,
        published=published,
        credentials=credentials,
        disabled_reasons=disabled_reasons,
        sync_status=sync_status,
        retries=retries,
        started=started,
        now=now,
    )
    rows = [
        _provider_row(root, source, scripts, inputs)
        for source, scripts in sorted(registered.items())
    ]
    snapshot_path = root / "data/asof/oil_current_snapshot.csv"
    derived_snapshots = []
    if data_exists(snapshot_path):
        derived_snapshots = [
            {
                key: row.get(key)
                for key in (
                    "source",
                    "series",
                    "observation_date",
                    "observation_hour_ending_utc",
                    "observation_age_hours",
                    "age_days",
                    "observation_freshness",
                    "release_state",
                    "collector_failed_this_run",
                    "coverage_ratio",
                    "latest_reported_period",
                )
            }
            for row in read_data_rows(snapshot_path)
        ]
    frontend_health = {}
    if publication and publication.get("external_health") is not None:
        frontend_health = dict(
            verified=True,
            generation=publication.get("generation"),
            external_health=publication["external_health"],
        )
    return dict(
        schema_version=1,
        generated_at=now.isoformat(),
        sync_started_at=started,
        sync_finished_at=sync_status.get("finished_at"),
        derived_snapshots=derived_snapshots,
        post_run_retries=sync_status.get("post_run_retries", []),
        frontend_health_index=frontend_health,
        presentation_published_at=publication.get("published_at")
        if publication
        else None,
        publication=dict(
            available=bool(publication),
            kind=publication.get("kind") if publication else None,
            generation=publication.get("generation") if publication else None,
            published_at=publication.get("published_at") if publication else None,
            revision_watermark=publication.get("revision_watermark")
            if publication
            else None,
            series=len(published),
        ),
        stored_catalog=dict(
            watermarks=coverage["watermarks"],
            computed_at=coverage["computed_at"],
            stale=bool(coverage.get("stale")),
            series=len(coverage["series"]),
            observations=sum(item["observations"] for item in coverage["series"]),
        ),
        providers=rows,
        limitations=[
            "No file modification time or normalization timestamp establishes upstream collection.",
            "Partial collection is not a claim that every source response succeeded or that history is complete.",
            "Missing periods are latest ingestion warnings; market holidays may explain irregular reports.",
            "Frequency-grid gaps and explicit source nulls do not by themselves prove an unfinished upstream backfill.",
            "Observed span alone cannot prove complete historical backfill. Null source values are not observations.",
            "Provider freshness is an aggregate; inspect individual series before using a dataset.",
        ],
    )


# Per-series detail (formerly every series' coverage and gaps: 97% of a 133 MB report rewritten after every sync) is
# not repeated here: it is the energy catalog's (fundamentals.duckdb, /api/energy). Readers use provider-level fields.
MISSING_PERIOD_SAMPLE = 50


def gaps_sample(details):
    """The first MISSING_PERIOD_SAMPLE latest-ingestion gaps of a provider (``missing_period_count`` has all)."""
    out = []
    for d in details:
        for gap in d["missing_periods"]:
            if len(out) >= MISSING_PERIOD_SAMPLE:
                return out
            out.append(dict(series_id=d["series_id"], **gap))
    return out


def write_health_report(root, sync_status=None):
    import os

    result = build_health_report(root, sync_status)
    path = Path(
        os.environ.get("SR_PROVIDER_HEALTH_PATH")
        or (
            str(
                Path(os.environ["SR_SYNC_STATUS_PATH"]).with_name(
                    "provider_health.json"
                )
            )
            if os.environ.get("SR_SYNC_STATUS_PATH")
            else Path(root) / "reports/provider_health.json"
        )
    )
    atomic_write_json(result, path)
    return result


if __name__ == "__main__":
    from backend.common.common import ROOT

    write_health_report(ROOT)
