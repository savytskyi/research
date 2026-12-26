"""Canonical EIA WTI, Brent and Henry Hub spot prices collected by pricing/sync.py.

FRED DCOILWTICO, DCOILBRENTEU and DHHNGSP republish the EIA series. They are frozen
(``collect: false`` in config/fred_series.json): no longer fetched, their CSVs kept
as history. Consumers that still use the legacy names ``wti_daily`` / ``brent_daily``
resolve them here. Mirrored by ``CANONICAL_SPOT`` in frontend/server/catalog/catalogData.ts.
"""

import json
from pathlib import Path

import pandas as pd

from backend.storage.path_io import read_data_rows


# legacy FRED dataset name -> (EIA pricing dataset, EIA series id, superseded FRED id)
CANONICAL_SPOT = {
    "wti_daily": ("pricing_wti_spot", "RWTC", "DCOILWTICO"),
    "brent_daily": ("pricing_brent_spot", "RBRTE", "DCOILBRENTEU"),
    "henry_hub_daily": ("pricing_henry_hub_spot", "RNGWHHD", "DHHNGSP"),
}


def spot_path(root, name, data=None):
    """``data`` overrides ``root/'data'`` (callers that hold lib.common.DATA)."""
    return (
        Path(data if data is not None else Path(root) / "data")
        / "clean/eia"
        / f"{CANONICAL_SPOT[name][0]}.csv"
    )


def spot_values(root, name, data=None):
    """{date: float | None} from the canonical EIA file; {} when it is not collected yet."""
    path = spot_path(root, name, data)
    series_id = CANONICAL_SPOT[name][1]
    values = {}
    for row in read_data_rows(path):
        if row.get("series") != series_id:
            raise ValueError(
                f"Unexpected EIA series in {path.name}: {row.get('series')}"
            )
        raw = (row.get("value") or "").strip()
        values[row["period"]] = float(raw) if raw not in ("", ".", "NA") else None
    return values


def spot_series(root, name, data=None):
    """Daily pd.Series indexed by Timestamp (NaN for missing), or None when absent."""
    values = spot_values(root, name, data)
    if not values:
        return None
    series = pd.Series(values, dtype=float)
    series.index = pd.to_datetime(series.index)
    return series.sort_index()


def spot_health(root, name):
    """Collection health of the canonical series from state/pricing_health.json."""
    path = Path(root) / "state/pricing_health.json"
    try:
        health = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    dataset = CANONICAL_SPOT[name][0]
    if health.get("status") == "running":
        return dict(
            status="running",
            checked_at=health.get("startedAt"),
            detail="Pricing synchronization is incomplete.",
        )
    collection = health.get("lastCollection") or {}
    failures = [f for f in collection.get("failures", []) if f.get("series") == dataset]
    return dict(
        status="error" if failures else "ok",
        checked_at=collection.get("finishedAt"),
        detail=failures[0].get("error") if failures else None,
    )
