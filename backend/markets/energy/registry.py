"""Run paired collectors feeding the normalized energy catalog."""

from dataclasses import dataclass

from backend.common.collector_config import collection_config, collectors


@dataclass(frozen=True)
class SourcePipeline:
    source: str
    collect: str
    validate: str
    timeout_seconds: int = 900
    tier: str = "daily"
    source_id: str | None = None
    state_file: str | None = None
    validate_after_failure: bool = False
    record_collection_state: bool = False
    allow_partial_commit: bool = False


SOURCE_PIPELINES = tuple(
    SourcePipeline(
        source=key,
        collect=spec["collect"],
        validate=spec["validate"],
        timeout_seconds=spec["timeout"],
        tier=tier,
        source_id=spec["source"],
        state_file=spec.get("state_file"),
        validate_after_failure=spec.get("validate_after_failure", False),
        record_collection_state=spec.get("record_collection_state", False),
        allow_partial_commit=spec.get("allow_partial_commit", False),
    )
    for key, spec, tier in collectors(collection_config(), "energy")
)


def sources_for_tier(tier):
    return tuple(
        pipeline.source for pipeline in SOURCE_PIPELINES if pipeline.tier == tier
    )


def run_sources(run_step, sources=None):
    """``sources`` limits collection to those names (a synchronization tier)."""
    failures = []
    for source in SOURCE_PIPELINES:
        if sources is not None and source.source not in sources:
            continue
        for step in (source.collect, source.validate):
            code = run_step(step, source.timeout_seconds)
            if code:
                failures.append((source.source, step, code))
                if not source.validate_after_failure or step == source.validate:
                    break
    return failures


def pipeline_timeout_seconds(sources=None):
    """Budget every independently timed collector/validator plus normalization.

    A fixed outer timeout could otherwise kill later unrelated sources after
    multiple earlier sources consumed their allowed individual timeouts.
    """
    return 1800 + sum(
        2 * source.timeout_seconds
        for source in SOURCE_PIPELINES
        if sources is None or source.source in sources
    )
