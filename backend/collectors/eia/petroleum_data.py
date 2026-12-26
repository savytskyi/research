"""EIA petroleum survey definitions and history checks used by collection, publication and audit."""

import json
import math
from pathlib import Path

import pandas as pd

from backend.common.common import ROOT
from backend.storage.path_io import data_exists, read_dataset_csv

COMPANY_NOTE = "EIA-814 reported imports only; estimates in national totals excluded. Includes territories; port PADD retained. Absent company/port/origin is not zero."


def config(root=ROOT):
    return json.loads((Path(root) / "config/eia_petroleum.json").read_text())


def clean_path(root, name):
    return Path(root) / "data/clean/eia_petroleum" / f"{name}.csv"


def validate_api(rows, cfg):
    frame = pd.DataFrame(rows)
    required = {
        "period",
        "series",
        "value",
        "units",
        "duoarea",
        "series-description",
        "product",
        "process",
    }
    if not required.issubset(frame.columns) or frame.empty:
        raise ValueError("Empty or malformed EIA petroleum response")
    for facet, allowed in cfg["facets"].items():
        if not frame[facet].isin(allowed).all():
            raise ValueError(f"Unexpected EIA {facet}")
    requested_series = cfg["facets"].get("series")
    if requested_series and set(frame.series) != set(requested_series):
        raise ValueError("Incomplete EIA response: requested series missing")
    # Production API supplies both monthly volumes and rates. Keep rates only,
    # excluding overlapping PADD totals while retaining U.S. and offshore areas.
    if cfg["metric"] == "production":
        frame = frame[
            frame.units.eq(cfg["unit"])
            & (
                frame.duoarea.str.startswith("S")
                | frame.duoarea.isin(["NUS", "R3FM", "R5F"])
            )
        ].copy()
    if frame.empty or not frame.units.eq(cfg["unit"]).all():
        raise ValueError("Unexpected or missing EIA units")
    pattern = r"\d{4}-\d{2}-\d{2}" if cfg["frequency"] == "weekly" else r"\d{4}-\d{2}"
    if not frame.period.str.fullmatch(pattern).all():
        raise ValueError("Unexpected EIA period frequency")
    pd.to_datetime(frame.period, errors="raise")
    for series, start in cfg.get("history_start_by_series", {}).items():
        frame = frame[~frame.series.eq(series) | frame.period.ge(start)].copy()
    if frame.empty:
        raise ValueError("No observations remain in verified EIA history")
    frame["source_value"] = frame.value
    frame["value"] = pd.to_numeric(frame.value, errors="coerce")
    invalid = (
        frame.value.isna()
        & ~frame.source_value.isna()
        & ~frame.source_value.astype(str).isin(["", "NA", "W", "--", "-", "(s)"])
    )
    if invalid.any() or any(
        not math.isfinite(float(v)) or v < 0 for v in frame.value.dropna()
    ):
        raise ValueError("Invalid EIA numeric values")
    if frame.duplicated(["series", "period"]).any():
        raise ValueError("Duplicate EIA observations")
    return frame


def read_company(path):
    path = Path(path)
    return (
        read_dataset_csv(
            path,
            dtype={
                "PORT_CODE": str,
                "GCTRY_CODE": str,
                "LINE_NUM": str,
                "PROD_CODE": str,
            },
            low_memory=False,
        )
        if data_exists(path)
        else pd.DataFrame()
    )


def validate_company(frame):
    required = {
        "period",
        "value",
        "units",
        "source_url",
        "source_row",
        "R_S_NAME",
        "PORT_CODE",
        "PORT_CITY",
        "GCTRY_CODE",
        "CNTRY_NAME",
        "publication_status",
    }
    if frame.empty or not required.issubset(frame.columns):
        raise ValueError("Missing or malformed company history")
    if not frame.units.eq("MBBL").all():
        raise ValueError("Invalid company units")
    if not frame.period.str.fullmatch(r"\d{4}-\d{2}").all():
        raise ValueError("Invalid company period")
    pd.to_datetime(frame.period, errors="raise")
    numeric = pd.to_numeric(frame.value, errors="raise").dropna()
    if any(not math.isfinite(float(v)) or v < 0 for v in numeric):
        raise ValueError("Invalid company quantity")
    if frame.duplicated(["source_url", "source_row"]).any():
        raise ValueError("Duplicate source workbook rows")
    rows = pd.to_numeric(frame.source_row, errors="raise")
    if rows.isna().any() or (rows < 2).any() or (rows % 1 != 0).any():
        raise ValueError("Invalid source workbook row")
    if not frame.publication_status.isin(
        ["monthly_revisable", "monthly_final_revisions"]
    ).all():
        raise ValueError("Invalid company publication status")
