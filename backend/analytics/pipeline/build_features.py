"""
Create conservative, human-readable model features from the monthly table.
No ML. Every feature is directly inspectable.
"""

import pandas as pd
from backend.analytics.pipeline.build_monthly_model_table import (
    MODEL_PUBLICATION_LOCK,
    expected_completeness,
)
from backend.common.common import (
    DATA,
    atomic_write_json,
    print_summary,
    read_json,
    utc_now,
)
from backend.common.file_lock import locked
from backend.storage.path_io import (
    atomic_write_csv,
    data_digest,
    data_exists,
    read_dataset_csv,
)

REBUILD_MODEL = (
    "Rebuild with python -m backend.analytics.pipeline.build_monthly_model_table."
)
# These published JODI values already carry their applicable coverage rules.
JODI_FEATURE_INPUTS = (
    "simple_balance_coverage_gated_kbd",
    "jodi_crude_production_kbd_saudi",
    "jodi_crude_production_kbd_russia",
    "jodi_crude_production_kbd_us",
    "jodi_crude_exports_kbd_saudi",
    "jodi_crude_exports_kbd_russia",
    "jodi_crude_imports_kbd_china",
    "jodi_total_products_demand_kbd_china",
    "jodi_total_products_demand_kbd_india",
)


def _build_features():
    src = DATA / "model" / "oil_monthly_model_table.csv"
    if not data_exists(src):
        return f"The monthly model table is missing. {REBUILD_MODEL}"

    build = read_json(src.with_suffix(".meta.json"))
    if not isinstance(build, dict):
        return f"Monthly model metadata is missing or unreadable. {REBUILD_MODEL}"
    if build.get("model_table_sha256") != data_digest(src):
        return f"Monthly model metadata does not match the dataset fingerprint. {REBUILD_MODEL}"

    df = read_dataset_csv(src)
    completeness = expected_completeness(df.columns)
    if build.get("completeness") != completeness:
        return f"Monthly model completeness mappings are missing or incorrect. {REBUILD_MODEL}"
    missing_flags = sorted(set(completeness.values()) - set(df.columns))
    if missing_flags:
        return f"Monthly model completeness flag columns are missing ({', '.join(missing_flags)}). {REBUILD_MODEL}"
    df["date"] = pd.to_datetime(df["date"])

    def complete_only(column):
        """Values of complete months only: a month-to-date aggregate is not comparable
        with full months, so changes and z-scores skip it."""
        x = pd.to_numeric(df[column], errors="coerce")
        if column in JODI_FEATURE_INPUTS:
            return x
        return x.where(df[completeness[column]].astype(str).eq("True"))

    # Changes are often more meaningful than absolute long-run levels.
    change_cols = [
        *JODI_FEATURE_INPUTS,
        "cftc_wti_managed_money_net_month_end",
        "ice_brent_managed_money_net_month_end",
        "baker_hughes_us_total_rigs_weekly_avg",
        "baker_hughes_us_oil_rigs_weekly_avg",
        "baker_hughes_us_gas_rigs_weekly_avg",
    ]
    for c in change_cols:
        if c in df:
            df[c + "_mom_change"] = complete_only(c).diff()

    # Rolling z-scores using only past/current observations (no future look-ahead).
    z_cols = [
        "eia_us_commercial_crude_stocks_month_end",
        "eia_cushing_crude_stocks_month_end",
        "simple_balance_coverage_gated_kbd",
        "cftc_wti_managed_money_net_month_end",
        "ice_brent_managed_money_net_month_end",
        "baker_hughes_us_oil_rigs_weekly_avg",
    ]
    for c in z_cols:
        if c in df:
            x = complete_only(c)
            mean = x.rolling(60, min_periods=24).mean()
            std = x.rolling(60, min_periods=24).std()
            df[c + "_z60"] = (x - mean) / std.replace(0, pd.NA)

    path = DATA / "model" / "oil_monthly_features.csv"
    atomic_write_csv(df, path)
    # Features inherit the model table's input provenance; derived columns inherit the
    # completeness flag of the column they are computed from.
    for c in change_cols:
        if c in completeness:
            completeness[c + "_mom_change"] = completeness[c]
    for c in z_cols:
        if c in completeness:
            completeness[c + "_z60"] = completeness[c]
    atomic_write_json(
        {
            **build,
            "completeness": completeness,
            "features_sha256": data_digest(path),
            "generated_at": utc_now(),
            "model_table_generated_at": build.get("generated_at"),
        },
        path.with_suffix(".meta.json"),
    )
    print_summary("MONTHLY FEATURES", df, date_col="date")
    print(f"\nSaved: {path}")


def main():
    with locked(DATA.parent, MODEL_PUBLICATION_LOCK):
        return _build_features()


if __name__ == "__main__":
    if error := main():
        raise SystemExit(error)
