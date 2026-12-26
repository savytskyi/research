"""Read provider manifests, access settings and upstream collection state."""

import hashlib
import json
from pathlib import Path
from typing import Any

from backend.common.redaction import redact_sensitive_text
from backend.markets.energy.registry import SOURCE_PIPELINES as ENERGY_PIPELINES

from .health_evidence import (
    read,
)

State = dict[str, Any]


PROVIDER_STATE_FILES = {
    **{p.source: p.state_file for p in ENERGY_PIPELINES if p.state_file},
    "GACC": "gacc_manifest.json",
    "Mysteel": "mysteel_manifest.json",
    "GIE AGSI": "gie_sync.json",
    "GIE ALSI": "gie_sync.json",
    "FRED": "fred_sync.json",
    "STEO": "steo_health.json",
    "OPEC": "opec_health.json",
    "CFTC": "cftc_fetch_health.json",
    "ICE": "ice_fetch_health.json",
    "CFTC TFF": "cftc_fx_tff_fetch_health.json",
    "Pricing": "pricing_health.json",
    "Market context": "market_context_health.json",
    "Petroleum trade": "petroleum_trade_health.json",
}


PREPARED_OUTPUTS = {
    "STEO": "data/derived/steo/index.json",
    "OPEC": "data/derived/opec/index.json",
    "Petroleum trade": "data/derived/petroleum_trade/index.json",
    "Market context": "data/clean/market_context/prepared.json",
    "Pricing": "data/derived/pricing/index.json",
}


def _provider_access(root: Path) -> tuple[dict, dict[str, str]]:
    """Read available credentials and reasons that providers are disabled."""

    from backend.common import app_settings

    credentials = app_settings.environment(root)
    from backend.collectors.asian_oil.sources import SOURCES as asian

    disabled_reasons = {
        cfg["source"]: cfg["permission"] for cfg in asian.values() if not cfg["enabled"]
    }
    from backend.collectors.monitoring.registry import SOURCE_PIPELINES as fast

    for pipeline in fast:
        if pipeline.opt_in_env and str(
            credentials.get(pipeline.opt_in_env, "")
        ).lower() not in ("1", "true", "yes"):
            disabled_reasons[pipeline.source] = f"{pipeline.opt_in_env} is not enabled"
    from backend.common.collector_config import frozen_jobs

    reason = frozen_jobs().get("tanker_activity/sync.py")
    if reason:
        disabled_reasons["Tanker activity"] = "Frozen: " + reason
    return credentials, disabled_reasons


def _state_path(source: str) -> str:
    if source == "Macro publisher vintages":
        return "reports/publisher_vintages.json"
    if source == "ALFRED":
        return "reports/point_in_time_availability.json"
    return "state/" + PROVIDER_STATE_FILES.get(source, f"{source}_health.json")


def _read_provider_state(root: Path, source: str) -> State:
    """Load provider evidence and assemble group-level health from its components."""
    state = read(root / _state_path(source))
    if source == "Macro publisher vintages" and state:
        state["status"] = "error" if state.get("errors") else "ok"
        state["last_success_at"] = max(state.get("checked", {}).values(), default=None)
    if source == "ALFRED":
        state["status"] = "error" if state.get("errors") else "ok"
        state["components"] = [
            p for p in state.get("series", []) if p.get("source") == "FRED"
        ]
        state["last_success_at"] = max(
            (
                p["last_successful_upstream_fetch"]
                for p in state["components"]
                if p.get("last_successful_upstream_fetch")
            ),
            default=None,
        )
    if source == "Market context":
        state["last_success_at"] = max(
            (
                p["last_success_at"]
                for p in state.get("sources", {}).values()
                if p.get("last_success_at")
            ),
            default=None,
        )
    if source == "Petroleum trade":
        state["status"] = (
            "partial"
            if any(p.get("status") != "ok" for p in state.get("sources", {}).values())
            else "ok"
        )
        state["components"] = [
            dict(provider=name, **p) for name, p in state.get("sources", {}).items()
        ]
    if source == "Aviation activity":
        parts = list(state.get("files", {}).values()) + [state.get("eurocontrol", {})]
        state["last_success_at"] = max(
            (
                p.get("last_success") or p.get("last_sync")
                for p in parts
                if p.get("last_success") or p.get("last_sync")
            ),
            default=None,
        )
        state["detail"] = (
            "Group health; inspect individual aviation providers for observations and historical coverage."
        )
    if source in ("GIE", "GIE AGSI", "GIE ALSI"):
        platform = {"GIE AGSI": "agsi", "GIE ALSI": "alsi"}.get(source)
        parts = [
            p
            for p in state.get("files", {}).values()
            if not platform or p.get("entity", {}).get("platform") == platform
        ]
        state["components"] = [
            {
                key: p[key]
                for key in (
                    "entity",
                    "status",
                    "last_sync",
                    "covered_ranges",
                    "covered_through",
                    "pending_windows",
                    "failed_window",
                    "detail",
                )
                if key in p
            }
            for p in parts
        ]
        state["last_success_at"] = max(
            (p["last_sync"] for p in parts if p.get("last_sync")), default=None
        )
        if platform:
            state["errors"] = [
                error
                for error in state.get("errors", [])
                if (
                    isinstance(error, dict)
                    and platform + ".gie.eu" in error.get("endpoint", "")
                )
                or (isinstance(error, str) and error.startswith(platform + "/"))
            ]
            state["detail"] = (
                f"{platform.upper()} platform health; individual entity checkpoints and historical progress retained."
            )
            state["status"] = (
                "error"
                if state.get("errors")
                or any(p.get("status") in ("error", "failed") for p in parts)
                else "partial"
                if any(p.get("status") == "partial" for p in parts)
                else "ok"
                if parts
                else state.get("status")
            )
    if source in ("Census", "Comext"):
        state = (
            read(root / "state/petroleum_trade_health.json")
            .get("sources", {})
            .get(source, {})
        )
        if source == "Census" and state.get("status") == "blocked":
            state["status"] = "permission_required"
    if source in ("CFTC", "ICE"):
        from backend.markets.energy.cot_health import fetch_health

        try:
            state = fetch_health(root, source)
        except (OSError, ValueError) as exc:
            state = {"_read_error": redact_sensitive_text(exc)}
    return state


def _merge_component_manifests(root: Path, source: str, state: State) -> State:
    from backend.collectors.asian_oil.sources import SOURCES as asian

    for filename, key in (
        ("asian_oil.json", "sources"),
        ("official_production.json", "files"),
        ("aviation_activity.json", "files"),
    ):
        subitems = read(root / "state" / filename).get(key, {})
        matching = [
            item
            for name, item in subitems.items()
            if item.get("source") == source
            or (
                filename == "asian_oil.json"
                and name in asian
                and asian[name]["source"] == source
            )
        ]
        if matching:
            components = [
                {
                    key: item[key]
                    for key in (
                        "source",
                        "status",
                        "last_success",
                        "last_sync",
                        "detail",
                        "errors",
                        "backfill",
                        "pending_documents",
                        "first_period",
                        "last_period",
                        "observations",
                    )
                    if key in item
                }
                for item in matching
            ]
            state = {
                **state,
                "components": components,
                "status": "error"
                if any(i.get("status") in ("error", "failed") for i in matching)
                else "disabled"
                if all(i.get("status") == "disabled" for i in matching)
                else "partial"
                if any(i.get("status") == "partial" for i in matching)
                else "ok",
                "last_success_at": max(
                    (
                        i.get("last_success") or i.get("last_sync")
                        for i in matching
                        if i.get("last_success") or i.get("last_sync")
                    ),
                    default=None,
                ),
                "errors": [
                    i.get("detail") or i.get("errors")
                    for i in matching
                    if i.get("errors") or i.get("status") in ("error", "failed")
                ],
            }
    return state


def _macro_provider_state(root: Path, source: str, state: State) -> State:
    if source == "Eurostat":
        from backend.collectors.eurostat.macro import MACRO

        state["components"] = [
            {
                "dataset": key,
                **item,
                "checked_at": item.get("checked_at")
                or item.get("last_checked_at")
                or item.get("last_sync"),
            }
            for key, item in state.get("files", {}).items()
            if key in MACRO
        ]
    if source == "CFTC TFF" and state:
        from backend.collectors.cftc.fx import FILE

        state["components"] = [
            {"dataset": FILE, **state, "checked_at": state.get("attempted_at")}
        ]
    from backend.markets.macro_market.us_data import RELEASES
    from backend.markets.macro_market.us_data import STATE as US_MACRO_STATE

    publisher_releases = {
        key for key, (provider, _) in RELEASES.items() if provider == source
    }
    if publisher_releases or source in (
        "FRED",
        "World Bank",
        "BIS",
        "ECB",
        "OECD",
        "IMF",
    ):
        key = "sources" if source == "FRED" else "indicators"
        if publisher_releases:
            statuses = read(root / US_MACRO_STATE)
            from backend.markets.macro_market.us_data import definitions

            state = {
                key: {
                    name: {
                        **statuses[release],
                        "provider_latest_observation": statuses[release]
                        .get("series", {})
                        .get(name, {})
                        .get("latest_observation"),
                    }
                    for name, cfg in definitions(root).items()
                    if (release := cfg["publisher"]["release"]) in publisher_releases
                    and release in statuses
                }
            }
        if source in ("BIS", "ECB", "OECD", "IMF"):
            from backend.markets.macro_market.data import DATASETS

            state = {
                key: {
                    name: item
                    for name, item in read(root / "state/macro_market.json").items()
                    if name in DATASETS and DATASETS[name][0] == source
                }
            }
        components = [
            {"dataset": dataset, **item}
            for dataset, item in state.get(key, {}).items()
            if item.get("status") != "frozen"
        ]
        errors = [
            {
                "dataset": item["dataset"],
                "detail": item.get("detail") or "Collection failed",
            }
            for item in components
            if item.get("status") == "error"
        ]
        succeeded = [
            item["checked_at"]
            for item in components
            if item.get("status") == "ok" and item.get("checked_at")
        ]
        if components:
            state = {
                **state,
                "components": components,
                "errors": errors,
                "status": "running"
                if state.get("status") == "running"
                else ("partial" if succeeded else "error")
                if errors
                else "ok",
                "last_success_at": max(succeeded, default=None),
            }
    return state


def _read_prepared_output(
    root: Path, source: str, disabled: bool, state: State
) -> tuple[str | None, State, State]:
    prepared_path = PREPARED_OUTPUTS.get(source)
    prepared = read(root / prepared_path) if prepared_path else {}
    if source == "Tanker activity" and not disabled:
        prepared_path = "data/derived/tanker_activity/current.json"
        prepared = read(root / prepared_path)
        try:
            path = (root / prepared["history_path"]).resolve()
            if not path.is_relative_to(
                (root / "data/derived/tanker_activity/versions").resolve()
            ):
                raise ValueError("Unsafe tanker evidence path")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != prepared["history_sha256"]:
                raise ValueError("Tanker evidence checksum mismatch")
            evidence = json.loads(content)
            state = dict(
                status="unavailable"
                if evidence.get("collection_status") == "no_reception"
                else "permission_required"
                if evidence.get("collection_status") == "permissions_blocked"
                else "partial",
                detail=evidence.get("collection_status"),
                sanctions=evidence.get("sanctions_refresh"),
                raw_record_count=evidence.get("raw_count"),
            )
        except (OSError, ValueError, KeyError) as exc:
            state = {"_read_error": redact_sensitive_text(exc)}
    return prepared_path, prepared, state
