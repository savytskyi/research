"""Completed backtests, next to the other private QuantLab reports.

``<id>.json`` is the summary that lists read. ``<id>.json.gz`` is the whole result
with its trade ledger. The same run saved again keeps its ID.
"""

import gzip
from pathlib import Path

from backend.analytics.events.reactions.study import StudyError
from backend.common.common import canonical_json_bytes, utc_now
from backend.storage.path_io import atomic_write_bytes

from .. import saved
from . import backtest

FOLDER = "reports/quantlab/backtests"
LABEL = dict(name=120, strategy_id=64)


def _label(raw):
    """Which saved strategy produced the run. It does not affect the result."""
    label = {}
    for key, limit in LABEL.items():
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or not 0 < len(value) <= limit):  # fmt: skip
            raise StudyError(f"Invalid {key}")
        label[key] = value
    version = raw.get("strategy_version")
    if version is not None and (type(version) is not int or version < 1):
        raise StudyError("Invalid strategy_version")
    return dict(label, strategy_version=version)


def run(registry, history, raw, progress):
    """Simulate a request ``{strategy, name, strategy_id, strategy_version}`` and keep the result."""
    if not isinstance(raw, dict) or set(raw) - {"strategy", "strategy_version", *LABEL}:
        raise StudyError("Unknown field in the backtest request")
    label = _label(raw)
    result = backtest.run(registry, history, raw.get("strategy"), progress)
    run_id = saved.digest([label, result["result_sha256"]])[:32]
    meta = dict(label, id=run_id, created_at=utc_now(), code_revision=saved.code_revision())  # fmt: skip
    result = dict(result, **meta)
    folder = Path(history.root) / FOLDER
    content = gzip.compress(canonical_json_bytes(result), 6, mtime=0)
    atomic_write_bytes(folder / f"{run_id}.json.gz", content)
    summary = {
        key: result[key]
        for key in ("config", "config_sha256", "result_sha256", "methodology", "periods", "limits")
    }  # fmt: skip
    summary.update(meta, currency=result["terms"]["currency"])
    atomic_write_bytes(folder / f"{run_id}.json", canonical_json_bytes(summary))
    return result
