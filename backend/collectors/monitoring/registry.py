"""Run paired monitoring collectors, with source-level access and health results."""

from dataclasses import dataclass
import os
from pathlib import Path
from backend.common.app_settings import load_environment
from typing import Callable
from backend.collectors.monitoring.provider_state import (
    ProviderResult,
    SKIP_CODES,
    portwatch_access,
    report_noncollection,
)
from backend.common.paths import ROOT

from backend.common.collector_config import collection_config, collectors
from backend.common.data_providers import disabled_sources


@dataclass(frozen=True)
class SourcePipeline:
    source: str
    collect: str
    validate: str
    timeout_seconds: int = 900
    tier: str = "slow"
    opt_in_env: str = ""
    access_check: Callable | None = None
    source_id: str | None = None


SOURCE_PIPELINES = tuple(
    SourcePipeline(
        source=key,
        collect=spec["collect"],
        validate=spec["validate"],
        timeout_seconds=spec["timeout"],
        tier=tier,
        source_id=spec["source"],
        opt_in_env=spec.get("opt_in_env", ""),
        access_check={"portwatch_access": portwatch_access, None: None}[
            spec.get("access_check")
        ],
    )
    for key, spec, tier in collectors(collection_config(), "fast")
)


def sources_for_tier(tier):
    return tuple(
        pipeline.source for pipeline in SOURCE_PIPELINES if pipeline.tier == tier
    )


# Ministry collection is deferred by request. Its manual verification script
# remains available, but is not a requirement of normal synchronization.
SOURCE_CHECKS = ()
# Future deterministic builders run only after every registered source validates.
DERIVED_STEPS: tuple[str, ...] = ()


def run_fast_pipeline(run_step, provider_results=None, root=None, sources=None):
    """Attempt every source; gate its validation and all dependent derivation.

    run_step(script, timeout_seconds) returns an exit code. Failures are returned
    separately from the legacy pipeline's failures. ``sources`` limits the run to
    those source names (a synchronization tier); None runs every registered source.
    """
    load_environment(ROOT)
    root = Path(root) if root is not None else ROOT
    results = provider_results if provider_results is not None else {}
    results.clear()
    failed = []
    disabled = disabled_sources(root)
    for source in SOURCE_PIPELINES:
        if sources is not None and source.source not in sources:
            continue
        if (source.source_id or source.source) in disabled:
            outcome = ProviderResult(
                "disabled", "Collection disabled in Data Sources settings"
            )
            results[source.source] = {"state": outcome.state, "reason": outcome.reason}
            report_noncollection(root, source.source, outcome)
            continue
        if source.opt_in_env and os.getenv(source.opt_in_env, "").lower() not in (
            "1",
            "true",
            "yes",
        ):
            outcome = ProviderResult("disabled", f"{source.opt_in_env} is not enabled")
            results[source.source] = {"state": outcome.state, "reason": outcome.reason}
            report_noncollection(root, source.source, outcome)
            print(
                f"{source.source}: disabled; experimental scheduled collection not enabled ({source.opt_in_env})"
            )
            continue
        try:
            outcome = (
                source.access_check(root, source.source)
                if source.access_check
                else None
            )
            if outcome is not None and not isinstance(outcome, ProviderResult):
                raise TypeError("Provider preflight must return ProviderResult or None")
        except Exception as exc:
            from backend.common.redaction import redact_sensitive_text

            outcome = ProviderResult("failed", redact_sensitive_text(exc))
        if outcome and outcome.state != "success":
            results[source.source] = {"state": outcome.state, "reason": outcome.reason}
            print(f"{source.source}: {outcome.state}; {outcome.reason}")
            report_noncollection(root, source.source, outcome)
            if outcome.state == "failed":
                failed.append((source.collect, outcome.exit_code))
            continue
        results[source.source] = {"state": "success", "reason": ""}
        for step in (source.collect, source.validate):
            code = run_step(step, source.timeout_seconds)
            if step == source.collect and code in SKIP_CODES:
                results[source.source] = {
                    "state": SKIP_CODES[code],
                    "reason": "Collector reported non-collection",
                }
                report_noncollection(
                    root, source.source, ProviderResult(SKIP_CODES[code])
                )
                break
            if code:
                results[source.source] = {
                    "state": "failed",
                    "reason": f"{step}: exit {code}",
                }
                report_noncollection(
                    root,
                    source.source,
                    ProviderResult("failed", f"{step}: exit {code}"),
                )
                failed.append((step, code))
                break
    for step, timeout in SOURCE_CHECKS:
        code = run_step(step, timeout)
        if code:
            failed.append((step, code))
    if not failed and all(row["state"] == "success" for row in results.values()):
        for step in DERIVED_STEPS:
            code = run_step(step, 900)
            if code:
                failed.append((step, code))
                break
    return failed
