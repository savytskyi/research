"""Run standalone or from sync_all.py; uses cached legacy data without fetching it."""

import argparse
import json
import os
import signal
import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from backend.common.common import ROOT
from backend.storage.path_io import data_digest, data_exists
from backend.common.file_lock import locked
from backend.markets.energy.adapters import Dataset, datasets, eia_loader, JODI
from backend.markets.energy.db import Database
from backend.markets.energy.registry import run_sources, SOURCE_PIPELINES
from backend.markets.energy.store import Store
from backend.markets.energy.store_ingest import _memory_exhausted
from backend.markets.energy.generation import publish
from backend.markets.energy.cot_health import fetch_health, record_fetch
from backend.common.paths import CHECKOUT
from backend.storage import for_root
from backend.common.job_module import job_command
from backend.common.process_group import exit_on_term, run_job_process

from backend.common.data_providers import disabled_sources


def run_step(step, timeout):
    outcome = run_job_process(
        job_command(sys.executable, step),
        cwd=CHECKOUT,
        timeout=timeout,
        env={**os.environ, "SR_STEP": step},
        termination_grace=1.0,
    )
    if outcome.timed_out:
        print(f"{step}: timed out after {timeout} seconds", file=sys.stderr, flush=True)
    elif outcome.launch_error:
        print(f"{step}: {outcome.launch_error}", file=sys.stderr, flush=True)
    return outcome.code


def upstream_successes(root):
    """Latest successful collector update per (source, dataset), from the run log (system.sqlite run_log)."""
    from backend.storage.system import read_run_log

    result = {}
    for row in read_run_log(root).itertuples(index=False):
        if row.status == "ok":
            result[(row.source, row.dataset)] = row.synced_at_utc
    return result


CollectionFailure = tuple[str, str, int]


@dataclass(frozen=True)
class CollectionEvidence:
    """Provider manifests used to gate ingestion and date successful upstream fetches."""

    upstream: dict[tuple[str, str], str | None]
    asian_sources: set[str]
    asian_health: dict[str, Any]
    official_sources: set[str]
    official_health: dict[str, Any]
    weather_health: dict[str, Any]
    activity_health: dict[str, Any]
    bts_health: dict[str, Any]
    eurostat_health: dict[str, Any]
    market_health: dict[str, Any]
    wb_health: dict[str, Any]
    petroleum_health: dict[str, Any]
    petroleum_validation: dict[str, Any]


def _record_collection_results(
    root, store, failed: list[CollectionFailure], collected, normalize_only
) -> set[str]:
    blocked = {source for source, _, _ in failed}
    for source, step, code in failed:
        store.record_failure(
            source,
            "collection",
            f"{step} failed (exit {code}); check source configuration and collector log",
        )
    if normalize_only:
        return blocked

    for pipeline in SOURCE_PIPELINES:
        source = pipeline.source
        if source not in collected or source in blocked:
            continue
        filename = pipeline.state_file if pipeline.record_collection_state else None
        health = _read_state(root / "state" / filename) if filename else {}
        status = health.get("status", "up_to_date")
        store.record_source_success(
            source,
            status="ok" if status == "up_to_date" else status,
            detail=health.get("detail"),
        )
        if pipeline.allow_partial_commit and status == "error":
            # Valid entity snapshots commit independently and remain eligible.
            failed.append((source, pipeline.collect, 1))
    return blocked


def _read_state(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text()) if path.exists() else {}


def _jodi_upstream_checks(state: Path) -> dict[tuple[str, str], str | None]:
    # HTML cache hits and extraction logs do not establish an upstream fetch.
    checks = []
    for filename in ("jodi_primary_manifest.json", "jodi_secondary_manifest.json"):
        files = _read_state(state / filename).get("files", {})
        checks.append(
            max(
                (
                    item["checked_at_utc"]
                    for item in files.values()
                    if item.get("checked_at_utc")
                ),
                default=None,
            )
        )
    primary, secondary = checks
    result = {
        ("JODI-extract", name): secondary
        if name.startswith(("total_products", "jet_kerosene"))
        else primary
        for name in JODI
    }
    # Product inventories require both native snapshots. Use the older verified check.
    result[("JODI-extract", "inventory_products")] = (
        min(checks) if all(checks) else None
    )
    return result


def _read_oil_source_evidence(state, store, only_sources, upstream, blocked, failed):
    from backend.collectors.official_production.io import read_text

    asian_state_path = state / "asian_oil.json"
    from backend.collectors.asian_oil.sources import SOURCES as ASIAN_SOURCES

    asian_source_names = {
        cfg["source"] for cfg in ASIAN_SOURCES.values() if cfg["enabled"]
    }
    selected_asian = (
        asian_source_names
        if not only_sources
        else asian_source_names.intersection(only_sources)
    )
    try:
        asian_health = (
            json.loads(read_text(asian_state_path)).get("sources", {})
            if selected_asian and asian_state_path.exists()
            else {}
        )
    except (OSError, ValueError) as error:
        asian_health = {}
        blocked.update(selected_asian)
        for source in selected_asian:
            failed.append((source, "asian_oil", 1))
            store.record_failure(
                source,
                "collection",
                f"Asian source state unavailable; previous data retained: {error}",
            )
    for name, item in asian_health.items():
        if name not in ASIAN_SOURCES or not ASIAN_SOURCES[name]["enabled"]:
            continue
        source = ASIAN_SOURCES[name]["source"]
        if source not in selected_asian:
            continue
        upstream[(source, name)] = item.get("last_success")
        if item.get("status") == "error" or item.get("errors"):
            store.record_failure(
                source,
                "collection",
                item.get("detail") or "Bounded history backfill incomplete",
            )
        elif item.get("status") == "partial":
            store.record_source_success(
                source, status="partial", detail=item.get("detail")
            )
    official_state_path = state / "official_production.json"
    from backend.collectors.official_production.sync import SOURCES as OFFICIAL_SOURCES

    official_source_names = {source for source, _ in OFFICIAL_SOURCES.values()}
    selected_official = (
        official_source_names
        if not only_sources
        else official_source_names.intersection(only_sources)
    )
    try:
        official_health = (
            json.loads(read_text(official_state_path)).get("files", {})
            if selected_official
            else {}
        )
    except (OSError, ValueError) as error:
        official_health = {}
        blocked.update(selected_official)
        for source in sorted(selected_official):
            failed.append((source, "official_production", 1))
            store.record_failure(
                source,
                "official_production",
                f"Official source state unavailable; previous data retained: {error}",
            )
    for name, item in official_health.items():
        upstream[(item["source"], name)] = item.get("last_success")
    return asian_source_names, asian_health, official_source_names, official_health


def _read_collection_evidence(
    root,
    store,
    only_sources,
    blocked: set[str],
    failed: list[CollectionFailure],
) -> CollectionEvidence:
    """Read the normalizer's upstream watermarks and per-dataset health once per run."""
    from backend.collectors.gie.adapter import SOURCES as gie_sources
    from backend.markets.macro_market.data import DATASETS as market_datasets
    from backend.markets.macro_market import us_data

    state = root / "state"
    upstream = upstream_successes(root)
    upstream.update(_jodi_upstream_checks(state))
    for source, dataset, filename in (
        ("GACC / China Customs", "china_petroleum_trade_monthly", "gacc_manifest.json"),
        ("Mysteel / Longzhong", "china_products_weekly", "mysteel_manifest.json"),
    ):
        upstream[(source, dataset)] = _read_state(state / filename).get(
            "last_upstream_success_at"
        )

    asian_sources, asian_health, official_sources, official_health = (
        _read_oil_source_evidence(
            state,
            store,
            only_sources,
            upstream,
            blocked,
            failed,
        )
    )

    weather_status = _read_state(state / "weather_sync.json")
    weather_health = weather_status.get("regions", {})
    if weather_status.get("status") == "running":
        weather_health = {
            name: {**item, "status": "running"} for name, item in weather_health.items()
        }
    for name, item in weather_health.items():
        upstream[("NOAA Weather", name)] = item.get("last_success")
    activity_health = _read_state(state / "aviation_activity.json").get("files", {})
    for name, item in activity_health.items():
        upstream[(item["source"], name)] = item.get("last_sync")
    bts_health = _read_state(state / "aviation_bts.json").get("files", {})
    for name, item in bts_health.items():
        # An unchanged BTS update marker is a successful check of the publisher.
        checks = (item.get("last_sync"), item.get("last_checked_at"))
        upstream[("BTS", name)] = max(filter(None, checks), default=None)

    for source, dataset, filename, field in (
        ("ENTSOG", "flows", "entsog_sync.json", "last_success"),
        (
            "Energy Institute",
            "annual",
            "energy_institute.json",
            "last_upstream_success_at",
        ),
        (
            "Energy Institute",
            "primary_energy_2024",
            "energy_institute_primary_2024.json",
            "last_upstream_success_at",
        ),
    ):
        path = state / filename
        if path.exists():
            upstream[(source, dataset)] = json.loads(path.read_text()).get(field)
    for name, item in _read_state(state / "gie_sync.json").get("files", {}).items():
        upstream[(gie_sources[item["entity"]["platform"]], name)] = item.get(
            "last_sync"
        )
    if any(source == "GIE" and step == "gie/validate.py" for source, step, _ in failed):
        blocked.update(("GIE AGSI", "GIE ALSI"))

    eurostat_health = _read_state(state / "eurostat_sync.json").get("files", {})
    for name, item in eurostat_health.items():
        upstream[("Eurostat", name)] = item.get("last_sync")
    market_health = _read_state(state / "macro_market.json")
    for name, item in market_health.items():
        if name in market_datasets:
            upstream[(market_datasets[name][0], name)] = item.get("checked_at")
    macro_names = {}
    for name, cfg in us_data.definitions(root).items():
        macro_names.setdefault(cfg["publisher"]["release"], []).append(name)
    for release, status in _read_state(state / "us_macro.json").items():
        if release not in us_data.RELEASES:
            continue
        provider, _ = us_data.RELEASES[release]
        for name in macro_names.get(release, ()):
            market_health[name] = status
            if status["status"] == "ok":
                upstream[(provider, name)] = status.get("checked_at")
    wb_health = _read_state(state / "world_bank.json").get("indicators", {})
    for name, item in wb_health.items():
        upstream[("World Bank", name)] = item.get("checked_at")

    return CollectionEvidence(
        upstream=upstream,
        asian_sources=asian_sources,
        asian_health=asian_health,
        official_sources=official_sources,
        official_health=official_health,
        weather_health=weather_health,
        activity_health=activity_health,
        bts_health=bts_health,
        eurostat_health=eurostat_health,
        market_health=market_health,
        wb_health=wb_health,
        petroleum_health=_read_state(state / "eia_petroleum.json"),
        petroleum_validation=_read_state(state / "eia_petroleum_validation.json").get(
            "groups", {}
        ),
    )


def _check_macro_and_cot(
    root,
    dataset: Dataset,
    evidence: CollectionEvidence,
    source_blocked: bool,
    dependency_failures: list[str],
    failed: list[CollectionFailure],
    sync_started_at: str | None,
) -> tuple[bool, list[str], dict]:
    """Apply per-series macro, international EIA and COT collection evidence."""
    from backend.collectors.eurostat.macro import MACRO as eurostat_macro

    if dataset.source == "EIA International":
        # A sibling's aggregate script failure cannot suppress a
        # checksum-verified dataset successfully committed this run.
        from backend.collectors.eia.international_integrity import (
            verified_clean,
            state as international_state,
        )

        try:
            item = international_state(root).get(dataset.name, {})
            verified_clean(root, dataset.name)
            source_blocked = item.get("status") != "ok"
            if sync_started_at:
                source_blocked = (
                    source_blocked or item.get("checked_at", "") < sync_started_at
                )
            if not source_blocked:
                dependency_failures = []
        except (OSError, ValueError, KeyError):
            source_blocked = True
        if source_blocked and not dependency_failures:
            failed.append((dataset.source, dataset.name, 1))
    cot_health = {}
    if dataset.source in ("CFTC", "ICE", "CFTC TFF"):
        cot_source = dataset.name if dataset.source == "CFTC TFF" else dataset.source
        cot_health = fetch_health(root, cot_source)
        source_blocked = source_blocked or cot_health["status"] in ("error", "running")
    if dataset.source == "Eurostat" and dataset.name in eurostat_macro:
        checked = evidence.eurostat_health.get(dataset.name, {})
        source_blocked = checked.get("status") != "ok" or data_digest(
            root / dataset.path
        ) != checked.get("sha256")
        if source_blocked:
            failed.append((dataset.source, dataset.name, 1))
    if dataset.source in ("ECB", "BIS", "OECD", "IMF") or dataset.path.startswith(
        "data/clean/us_macro/"
    ):
        status = evidence.market_health.get(dataset.name, {}).get("status")
        if status == "ok":
            dependency_failures = [
                step
                for step in dependency_failures
                if step not in ("macro_market/sync.py", "macro_market/sync_us.py")
            ]
        elif status in ("error", "unavailable"):
            source_blocked = True
            if status == "error":
                failed.append((dataset.source, dataset.name, 1))
    return source_blocked, dependency_failures, cot_health


def _check_provider_snapshots(
    root,
    dataset: Dataset,
    evidence: CollectionEvidence,
    source_blocked: bool,
    dependency_failures: list[str],
    failed: list[CollectionFailure],
    blocked: set[str],
) -> tuple[bool, list[str]]:
    """Apply snapshot-specific readiness rules, including sibling failure isolation."""
    from backend.collectors.official_production.io import read_bytes

    if dataset.source in evidence.asian_sources:
        # Each provider commits independently. A sibling outage must
        # not suppress verified monthly snapshots from this provider.
        from backend.collectors.asian_oil.validate import (
            validate_payload as validate_asian_payload,
        )
        from backend.collectors.asian_oil.sync import (
            document_valid as asian_document_valid,
        )

        item = evidence.asian_health.get(dataset.name, {})
        try:
            content = read_bytes(root / dataset.path)
            validate_asian_payload(json.loads(content))
            source_blocked = sha256(content).hexdigest() != item.get("clean_sha256")
            source_blocked = source_blocked or any(
                not asian_document_valid(root, d, require_parser=False)
                for d in item.get("documents", {}).values()
                if d.get("clean_sha256")
            )
            if not source_blocked:
                dependency_failures = []
        except (OSError, ValueError, KeyError):
            source_blocked = True
        if item.get("status") == "error" or source_blocked:
            failed.append((dataset.source, dataset.name, 1))
    if (
        dataset.name in evidence.activity_health
        and dataset.source == evidence.activity_health[dataset.name]["source"]
    ):
        item = evidence.activity_health[dataset.name]
        validation_failed = any(
            source == "Aviation activity" and step == "aviation/activity_validate.py"
            for source, step, _ in failed
        )
        source_blocked = item["status"] != "ok"
        # A failed sibling snapshot must not block this dataset. Verify
        # its own committed checksum even during cached normalization.
        if not source_blocked and item.get("sha256"):
            from backend.collectors.aviation.activity_validate import validate_snapshot

            try:
                validate_snapshot(root, dataset.name, item)
            except Exception:
                source_blocked = True
        elif validation_failed and not item.get("sha256"):
            source_blocked = True
        if source_blocked and item["status"] != "disabled":
            failed.append((dataset.source, dataset.name, 1))
    if dataset.source in evidence.official_sources and dataset.path.startswith(
        "data/clean/official_production/"
    ):
        item = evidence.official_health.get(dataset.name, {})
        path = root / dataset.path
        try:
            source_blocked = (
                item.get("source") != dataset.source
                or item.get("status") != "ok"
                or sha256(read_bytes(path)).hexdigest() != item.get("clean_sha256")
            )
        except OSError:
            source_blocked = True
        if source_blocked:
            failed.append((dataset.source, dataset.name, 1))
    if dataset.source == "BTS":
        # Cached normalization must not erase a failed collection status.
        source_blocked = (
            source_blocked
            or evidence.bts_health.get(dataset.name, {}).get("status") != "ok"
        )
        if source_blocked and dataset.source not in blocked:
            failed.append((dataset.source, dataset.name, 1))
    if dataset.source == "World Bank" and dataset.name in evidence.wb_health:
        # Each indicator commits independently. A failed road/aviation
        # refresh must not suppress validated population/GDP updates.
        source_blocked = evidence.wb_health[dataset.name].get("status") != "ok"
    if dataset.source == "NOAA Weather":
        # Regional snapshots commit independently; an NHC or another
        # region's outage must not suppress successful daily history.
        validation_failed = any(
            source == "NOAA Weather" and step == "weather/validate.py"
            for source, step, _ in failed
        )
        source_blocked = (
            validation_failed
            or evidence.weather_health.get(dataset.name, {}).get("status") != "ok"
        )
    if dataset.source == "EIA" and dataset.dependencies == ("pricing/sync.py",):
        # Canonical spot (lib/spot_prices.py): pricing/sync.py exits 1 for any sibling
        # failure (contract sources, archival ranks); only this series' own failure blocks it.
        from backend.markets.pricing.spot_prices import CANONICAL_SPOT, spot_health

        name = next(n for n, (d, _, _) in CANONICAL_SPOT.items() if d == dataset.name)
        if spot_health(root, name).get("status") == "error":
            source_blocked = True
            failed.append((dataset.source, dataset.name, 1))
        else:
            dependency_failures = [
                step for step in dependency_failures if step != "pricing/sync.py"
            ]
    if dataset.source == "EIA" and dataset.name.startswith("petroleum_"):
        name = dataset.name.removeprefix("petroleum_")
        collection_status = evidence.petroleum_health.get(name, {}).get("status")
        validation_status = evidence.petroleum_validation.get(name, {}).get("status")
        source_blocked = source_blocked or collection_status == "error"
        # Siblings commit independently; a company-file outage must not
        # suppress successful API groups in the shared collector.
        if collection_status == "ok":
            dependency_failures = [
                step for step in dependency_failures if step != "eia/petroleum.py"
            ]
        if validation_status == "ok":
            dependency_failures = [
                step
                for step in dependency_failures
                if step != "eia/petroleum_validate.py"
            ]
        elif validation_status == "error":
            source_blocked = True
        if source_blocked and not dependency_failures:
            failed.append((dataset.source, dataset.name, 1))
    return source_blocked, dependency_failures


def _verify_inventory(root, dataset: Dataset, failed: list[CollectionFailure]) -> bool:
    """Check the official inventory's own state, checksum and collector steps."""
    from backend.collectors.official_inventories.sync import run as verify_inventory

    # DESNZ and Statistics Canada also supply production and trade data.
    # Their other pipelines cannot veto this independently verified snapshot.
    own_pipeline_failed = any(
        source == dataset.source and step in dataset.dependencies
        for source, step, _ in failed
    )
    health = _read_state(root / f"state/official_inventories_{dataset.name}.json")
    if health.get("status") != "ok":
        raise ValueError(
            health.get("detail") or "Official inventory refresh not verified"
        )
    verify_inventory(dataset.name, root, validate_only=True)
    return own_pipeline_failed


def _upstream_key(dataset: Dataset) -> tuple[str, str]:
    source, name = dataset.source, dataset.name
    if source == "EIA" and name.startswith("petroleum_"):
        return "EIA petroleum", name.removeprefix("petroleum_")
    if source == "GACC":
        return "GACC / China Customs", "china_petroleum_trade_monthly"
    if source == "Mysteel":
        return "Mysteel / Longzhong", "china_products_weekly"
    return ("JODI-extract" if source == "JODI" else source), name


def _record_unchanged_snapshot(
    store, root, dataset: Dataset, official: bool, upstream_success_at
) -> bool:
    """Reuse an unchanged ingestion, refreshing only its upstream watermark."""
    # Filter one dataset before comparing run order to acquisition order.
    sql = """WITH history AS MATERIALIZED (
               SELECT id, status, input_sha256, upstream_success_at, input_acquired_at
               FROM sync_runs WHERE source=? AND dataset=?
           ), latest AS (
               SELECT * FROM history ORDER BY id DESC LIMIT 1
           ), summary AS (
               SELECT count(*) FILTER (WHERE status IN ('running','applying')) AS pending,
                      max(CAST(input_acquired_at AS TIMESTAMPTZ))
                          FILTER (WHERE status='ok') AS newest_acquisition
               FROM history
           )
           SELECT id,status,input_sha256,upstream_success_at FROM latest
           CROSS JOIN summary
           WHERE pending=0 AND (newest_acquisition IS NULL
                                OR CAST(input_acquired_at AS TIMESTAMPTZ) >= newest_acquisition)"""
    params = (dataset.source, dataset.name)
    try:
        previous = store.db.execute(sql, params).fetchone()
    except Exception as exc:
        if not _memory_exhausted(exc):
            raise
        # The previous reporter's writer lease can still hold its index pages.
        store.db.storage.database(store.db.name).release()
        previous = store.db.execute(sql, params).fetchone()
    path = root / dataset.path
    adapter_current = True
    if official:
        from backend.collectors.official_production.adapter import ADAPTER_VERSION

        definitions = store.db.execute(
            """SELECT s.definition FROM series s JOIN dataset_series d ON d.series_id=s.id
            WHERE d.source=? AND d.dataset=? AND EXISTS (SELECT 1 FROM observations o WHERE o.series_id=s.id)""",
            (dataset.source, dataset.name),
        ).fetchall()
        adapter_current = bool(definitions) and all(
            json.loads(r["definition"]).get("metadata", {}).get("adapter_version")
            == ADAPTER_VERSION
            for r in definitions
        )
    if not adapter_current or not previous or previous["status"] != "ok":
        return False
    if not data_exists(path) or previous["input_sha256"] != data_digest(path):
        return False
    # A writer may have started while the digest was being read. Route
    # uncertain matches through ingest so the new receipt advances the head.
    if store.db.execute(
        "SELECT 1 FROM sync_runs WHERE source=? AND dataset=? AND id>? LIMIT 1",
        (dataset.source, dataset.name, previous["id"]),
    ).fetchone():
        return False
    if upstream_success_at and (
        not previous["upstream_success_at"]
        or upstream_success_at > previous["upstream_success_at"]
    ):
        priority = "background" if dataset.source == "UN Comtrade" else "bulk"
        with store.db.write(priority=priority) as con:
            con.execute(
                "UPDATE sync_runs SET upstream_success_at=? WHERE id=?",
                (upstream_success_at, previous["id"]),
            )
    print(f"{dataset.source}: unchanged normalized snapshot; ingestion skipped")
    return True


def _normalize_datasets(
    store,
    root,
    evidence: CollectionEvidence,
    only_sources,
    blocked: set[str],
    failed: list[CollectionFailure],
    failed_steps,
    sync_started_at,
    normalize_only,
):
    for dataset in datasets(root, sources=only_sources):
        if not normalize_only and "eia/gas_weekly.py" in dataset.dependencies:
            continue  # The weekly collector publishes its per-series outcomes.
        if only_sources and dataset.source not in only_sources:
            continue
        dependency_failures = sorted(
            set(dataset.dependencies).intersection(failed_steps)
        )
        source_blocked, dependency_failures, cot_health = _check_macro_and_cot(
            root,
            dataset,
            evidence,
            dataset.source in blocked,
            dependency_failures,
            failed,
            sync_started_at,
        )
        source_blocked, dependency_failures = _check_provider_snapshots(
            root,
            dataset,
            evidence,
            source_blocked,
            dependency_failures,
            failed,
            blocked,
        )
        if dataset.path.startswith("data/clean/official_inventories/"):
            try:
                source_blocked = _verify_inventory(root, dataset, failed)
            except (OSError, ValueError, KeyError) as error:
                store.record_failure(dataset.source, dataset.name, str(error))
                failed.append((dataset.source, dataset.name, 1))
                continue
        if source_blocked or dependency_failures:
            detail = "Collection or validation failed; normalization skipped"
            collector_detail = (
                (evidence.wb_health if dataset.source == "World Bank" else {})
                .get(dataset.name, {})
                .get("detail")
            )
            if source_blocked and collector_detail:
                detail += f": {collector_detail}"
            if (
                source_blocked
                and not dependency_failures
                and dataset.source in ("CFTC", "ICE", "CFTC TFF")
            ):
                failed.append((dataset.source, dataset.name, 1))
            if dependency_failures:
                detail += ": " + ", ".join(dependency_failures)
                failed.append((dataset.source, dataset.name, 1))
            store.record_failure(dataset.source, dataset.name, detail)
            continue
        upstream_success_at = evidence.upstream.get(_upstream_key(dataset))
        official = (
            dataset.name in evidence.official_health
            and dataset.source == evidence.official_health[dataset.name]["source"]
        )
        if not normalize_only and (
            dataset.source in ("Energy Institute", "UN Comtrade") or official
        ):
            if _record_unchanged_snapshot(
                store, root, dataset, official, upstream_success_at
            ):
                continue
        ok = store.ingest(
            dataset.source,
            dataset.name,
            dataset.loader,
            root / dataset.path,
            upstream_success_at=cot_health.get("last_success_at")
            if cot_health
            else upstream_success_at,
        )
        print(
            f"Energy {dataset.source}/{dataset.name}: {'ok' if ok else 'error (previous data retained)'}"
        )
        if not ok:
            failed.append((dataset.source, dataset.name, 1))


def sync(
    root=ROOT,
    *,
    failed_steps=(),
    normalize_only=False,
    only_sources=None,
    sync_started_at=None,
    collect_sources=None,
):
    """collect_sources (a synchronization tier) collects only those registry sources.

    Tier collections are disjoint and every collector holds its own lock, so they
    run before taking the catalog lock: a long daily ENTSOG collection must not
    stall intraday normalization. Without it, the same lock covers collection,
    SQLite writes and publication, avoiding mixed runs.
    """
    root = Path(root)
    disabled = disabled_sources(root)
    disabled_pipelines = {
        pipeline.source
        for pipeline in SOURCE_PIPELINES
        if pipeline.source_id in disabled
    }
    collected = (
        {pipeline.source for pipeline in SOURCE_PIPELINES}
        if collect_sources is None
        else set(collect_sources)
    ) - disabled_pipelines
    tier_failed = (
        run_sources(run_step, collected if disabled_pipelines else collect_sources)
        if collect_sources is not None and not normalize_only
        else None
    )
    with locked(root, "energy"):
        failed = (
            []
            if normalize_only
            else tier_failed
            if tier_failed is not None
            else run_sources(run_step, collected)
            if disabled_pipelines
            else run_sources(run_step)
        )
        store = (
            Store(root, write_priority="background")
            if only_sources and set(only_sources) == {"UN Comtrade"}
            else Store(root)
        )
        try:
            blocked = _record_collection_results(
                root, store, failed, collected, normalize_only
            )
            # Cached extraction must not clear an outer collector failure.
            step = "cftc/40_sync_disaggregated.py"
            if step in failed_steps:
                record_fetch(
                    root,
                    "CFTC",
                    "error",
                    f"{step} failed; retained cached observations",
                )
            evidence = _read_collection_evidence(
                root, store, only_sources, blocked, failed
            )
            _normalize_datasets(
                store,
                root,
                evidence,
                only_sources,
                blocked,
                failed,
                failed_steps,
                sync_started_at,
                normalize_only,
            )
            generation = (
                publish(store, sources=set(only_sources))
                if only_sources
                else publish(store)
            )
            print(
                f"Published energy generation {generation.get('generation')}: {generation.get('derived')} series "
                f"derived; {len(failed)} failures"
            )
        finally:
            store.close()
    return failed


def publish_weekly_gas_storage(root, configured, *, failed=None):
    """Publish validated working gas snapshots and retain failed series."""
    failed = dict(failed or {})
    with locked(root, "energy"):
        storage = for_root(root)
        with storage.read("system") as con:
            upstream = dict(
                con.execute(
                    "SELECT dataset, max(synced_at_utc) FROM run_log "
                    "WHERE source='EIA' AND status='ok' AND dataset GLOB 'us_working_gas_storage_*' "
                    "GROUP BY dataset"
                ).fetchall()
            )
        store = Store(root)
        try:
            for name, cfg in configured.items():
                if name in failed:
                    store.record_failure("EIA", name, failed[name])
                    continue
                if not store.ingest(
                    "EIA",
                    name,
                    eia_loader(name, cfg),
                    root / f"data/clean/eia/{name}.csv",
                    upstream_success_at=upstream.get(name),
                ):
                    failed[name] = "Working gas snapshot failed normalization"
            generation = publish(store, sources={"EIA"})
        finally:
            store.close()
        if failed:
            print(
                "Incomplete EIA weekly storage coverage: " + ", ".join(sorted(failed))
            )
        print(f"Published EIA storage in energy generation {generation['generation']}")
        return dict(generation, incomplete_storage=sorted(failed))


def publish_macro_vintages(root, cutoff):
    """Refresh catalog metadata and its vintage cutoff from committed editions."""
    from backend.markets.macro_market.publisher_vintages import CATALOG_SOURCES

    with locked(root, "energy"):
        with Database(root).read() as con:
            published = con.execute(
                "SELECT vintage_cutoff FROM energy_publications WHERE status='published' "
                "AND (scope='full' OR list_has_all(sources, ?)) "
                "ORDER BY generation DESC LIMIT 1",
                [sorted(CATALOG_SOURCES)],
            ).fetchone()
            if published and published[0] >= cutoff:
                return
        store = Store(root)
        try:
            result = publish(store, sources=CATALOG_SOURCES)
            print(
                f"Published macro vintages in energy generation {result['generation']}"
            )
        finally:
            store.close()


def rebuild_presentation(root=ROOT):
    """Rebuild from committed revisions only; no ingestion or collection claims."""
    with locked(root, "energy"):
        store = Store(root)
        try:
            return publish(store)
        finally:
            store.close()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, exit_on_term)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--failed-step",
        action="append",
        default=[],
        help="Failed upstream script from this sync_all run",
    )
    parser.add_argument(
        "--normalize-only",
        action="store_true",
        help="Rebuild from existing local files without network collection or asserting new upstream success",
    )
    parser.add_argument(
        "--source",
        action="append",
        help="Normalize/publish selected source names from cached files; requires --normalize-only",
    )
    parser.add_argument(
        "--sync-started-at",
        help="Current parent run watermark for per-series collection evidence",
    )
    parser.add_argument(
        "--collect-source",
        action="append",
        help="Collect only these energy/registry.py sources (synchronization tier); repeatable",
    )
    parser.add_argument(
        "--scope-source",
        action="append",
        help="Normalize/publish only these catalog sources after collection; repeatable",
    )
    parser.add_argument(
        "--no-collect",
        action="store_true",
        help="Collect no energy/registry.py source; normalize --scope-source only (focused scheduler runs)",
    )
    args = parser.parse_args()
    if args.no_collect and args.collect_source:
        parser.error("use --collect-source or --no-collect, not both")
    if args.source and not args.normalize_only:
        parser.error("--source requires --normalize-only")
    if args.source and args.scope_source:
        parser.error("use --source or --scope-source, not both")
    raise SystemExit(
        1
        if sync(
            failed_steps=args.failed_step,
            normalize_only=args.normalize_only,
            only_sources=args.source or args.scope_source,
            sync_started_at=args.sync_started_at,
            collect_sources=[] if args.no_collect else args.collect_source,
        )
        else 0
    )
