"""Provider outcomes shared by collectors and the synchronization orchestrator.

Reserved collection exit codes describe intentional non-collection. All other
nonzero codes (including validation codes) remain failures.
"""

from dataclasses import dataclass
from typing import Literal
from pathlib import Path

from backend.common.collector_config import collection_config, collectors
from backend.common.common import read_json
from backend.collectors.monitoring.portwatch_policy import portwatch_status
from backend.collectors.monitoring.notices_config import URLS

ProviderState = Literal[
    "success", "failed", "permission_required", "disabled", "unavailable"
]
SKIP_CODES = {20: "permission_required", 21: "disabled", 22: "unavailable"}


@dataclass(frozen=True)
class ProviderResult:
    state: ProviderState
    reason: str = ""

    def __post_init__(self):
        if self.state not in ("success", "failed", *SKIP_CODES.values()):
            raise ValueError(f"Invalid provider state: {self.state}")

    @property
    def exit_code(self):
        return next(
            (code for code, state in SKIP_CODES.items() if state == self.state),
            1 if self.state == "failed" else 0,
        )


def record_noncollection(root, source, result):
    """Retain prior success/freshness evidence; never label a skip as a refresh."""
    from backend.common.common import atomic_write_json, utc_now
    from backend.common.file_lock import locked

    with locked(root, "fast_source_freshness"):
        path = root / "state" / f"{source}_health.json"
        try:
            row = read_json(path, {})
        except (OSError, ValueError):
            row = {}
        if not isinstance(row, dict):
            row = {}
        row.setdefault("schema_version", "2")
        row.setdefault("freshness_status", "unknown")
        detail = result.reason or (
            row.get("detail") if row.get("poll_status") == result.state else None
        )
        # The orchestrator only knows an exit code; keep the collector's own explanation of the
        # failure (e.g. which dataset failed and why) that it recorded moments earlier.
        prior = row.get("detail")
        if (
            result.state == "failed"
            and row.get("poll_status") in ("failed", "partial")
            and isinstance(prior, str)
            and prior
            and prior not in (detail or "")
        ):
            detail = f"{detail} — collector reported: {prior}" if detail else prior
        attempted_at = utc_now()
        row.update(
            source=source,
            checked_at=attempted_at,
            last_attempt_at=attempted_at,
            poll_status=result.state,
            detail=detail or "Collector reported non-collection",
        )
        atomic_write_json(row, path)
        write_freshness_report(root, source)


def report_noncollection(root, source, result):
    """Record a skip or failure; telemetry cannot change the provider outcome."""
    try:
        record_noncollection(root, source, result)
    except Exception as exc:
        from backend.common.redaction import redact_sensitive_text

        print("Provider status telemetry unavailable: " + redact_sensitive_text(exc))


def portwatch_access(root, source, *, history=False):
    root = Path(root)
    status = portwatch_status(root, history=history)
    if status.state == "available":
        return None
    result = ProviderResult(status.state, status.reason)
    report_noncollection(root, source, result)
    return result


def write_freshness_report(root, source):
    """Project collector health rows to the common CSV under the caller's lock."""
    import pandas as pd

    from backend.collectors.monitoring.schemas import SCHEMAS
    from backend.storage.path_io import atomic_write_csv

    registered = (name for name, _, _ in collectors(collection_config(), "fast"))
    rows = []
    for name in dict.fromkeys((*registered, *URLS, "saudi_energy", source)):
        try:
            health = read_json(root / "state" / f"{name}_health.json", {})
            if isinstance(health, dict) and health:
                rows.append(health)
        except (OSError, ValueError):
            continue
    atomic_write_csv(
        pd.DataFrame(rows, columns=SCHEMAS["source_freshness"]),
        root / "reports/fast_source_freshness.csv",
    )
