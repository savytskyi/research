"""Validate pricing identity and observations before committing source history."""

from datetime import date

import pandas as pd

ARCHIVE_END = "2024-04-05"
PRICE_UNITS = {"$/BBL": "USD/barrel", "$/GAL": "USD/gallon", "$/MMBTU": "USD/MMBtu"}


def validate_frame(frame, cfg, name, as_of=None):
    if not {"period", "value", "series", "units"} <= set(frame.columns):
        raise ValueError(f"Invalid pricing columns: {name}")
    if cfg.get("expected_unit") not in PRICE_UNITS:
        raise ValueError(f"Unsupported pricing unit: {name}")
    for column, expected in [
        ("series", cfg["series_id"]),
        ("units", cfg["expected_unit"]),
    ]:
        if frame[column].isna().any() or not frame[column].eq(expected).all():
            raise ValueError(f"Invalid pricing identity or units: {name}")
    # Daily dates must remain daily dates: reject timestamps, missing dates and
    # future missing-value rows as well as future numeric observations.
    if not frame["period"].astype(str).str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
        raise ValueError(f"Invalid pricing date: {name}")
    index = pd.DatetimeIndex(pd.to_datetime(frame["period"], errors="raise"))
    if index.has_duplicates:
        raise ValueError(f"Duplicate pricing dates: {name}")
    if (index > pd.Timestamp(as_of or date.today())).any():
        raise ValueError(f"Invalid or future pricing date: {name}")
    raw = frame["value"].replace(["", ".", "-", "--", "NA", "N/A"], float("nan"))
    values = pd.to_numeric(raw, errors="raise")
    if values.isin([float("inf"), -float("inf")]).any():
        raise ValueError(f"Nonfinite pricing value: {name}")
    if (
        cfg.get("archival")
        and (index[values.notna().to_numpy()] > pd.Timestamp(ARCHIVE_END)).any()
    ):
        raise ValueError(
            f"EIA archival cutoff changed: review {name} before publishing"
        )
