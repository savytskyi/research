"""Source IDs, schedules and collector bindings shared by scheduling and reporting."""

from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path

from backend.common.paths import CHECKOUT

CONFIG = "config/data_sources.json"


def read_config(root):
    return json.loads((Path(root) / CONFIG).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def collection_config():
    """Checked-in definitions used by the tier runners and provider controls."""
    return read_config(CHECKOUT)


def collectors(config, group):
    """Yield declared jobs in execution order with the tier of their owning source."""
    sources = {row["id"]: row for row in config["sources"]}
    for job, spec in config.get("collectors", {}).items():
        if job.startswith(group + ":"):
            yield job.split(":", 1)[1], spec, sources[spec["source"]]["tier"]


def source_rows(config):
    """Attach collector job IDs to their source for scheduler and health consumers."""
    jobs = defaultdict(list)
    health_rows = defaultdict(list)
    for job, spec in config.get("collectors", {}).items():
        sid = spec["source"]
        jobs[sid].append(job.removeprefix("step:"))
        if job.startswith(("fast:", "energy:")):
            health_rows[sid].append(job.split(":", 1)[1])
    return [
        {
            **row,
            "jobs": [*row.get("jobs", ()), *jobs[row["id"]]],
            "providers": row.get("providers", health_rows[row["id"]]),
        }
        for row in config["sources"]
    ]


def frozen_jobs():
    """Read the explicit reasons which exclude jobs from default tiers."""
    return {
        job.removeprefix("fast:"): source["frozen"]
        for source in source_rows(collection_config())
        if isinstance(source.get("frozen"), str)
        for job in source["jobs"] or source.get("stages", ())
    }
