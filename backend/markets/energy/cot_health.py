"""COT fetch health is independent of cached extraction and normalization."""

import json
from pathlib import Path
from backend.common.common import atomic_write_json, utc_now
from backend.storage.system import read_run_log


def fetch_health(root, source):
    root = Path(root)
    path = root / "state" / f"{source.lower()}_fetch_health.json"
    if path.exists():
        return json.loads(path.read_text())
    # Legacy extraction logs are NOT evidence of a download. Only this collector
    # dataset is written after the upstream aggregate has been committed.
    # The collector run log (system.sqlite run_log, formerly logs/sync_runs.csv).
    success = None
    log = read_run_log(root)
    for row in log.itertuples(index=False):
        if (
            row.source == source
            and row.dataset == "disaggregated_futures_only"
            and row.status == "ok"
        ):
            success = row.synced_at_utc
    return {
        "status": "unknown",
        "last_success_at": success,
        "detail": "Legacy fetch success retained; latest fetch outcome not recorded",
    }


def record_fetch(root, source, status, detail=""):
    previous = fetch_health(root, source)
    now = utc_now()
    state = {
        "status": status,
        "attempted_at": now,
        "last_success_at": now if status == "ok" else previous.get("last_success_at"),
        "detail": detail,
    }
    atomic_write_json(
        state, Path(root) / "state" / f"{source.lower()}_fetch_health.json"
    )
    return state


def run_fetch(root, source, fetch):
    record_fetch(root, source, "running", "Upstream fetch in progress")
    try:
        result = fetch()
    except Exception as error:
        record_fetch(root, source, "error", str(error))
        raise
    # A collector may describe what it committed (e.g. the latest position date and file URL).
    record_fetch(
        root,
        source,
        "ok",
        result
        if isinstance(result, str) and result
        else "Upstream aggregate committed successfully",
    )
    return result
