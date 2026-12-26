import pandas as pd
from backend.analytics.pipeline.build_monthly_model_table import MODEL_PUBLICATION_LOCK
from backend.common.common import DATA, ROOT, read_json, utc_now
from backend.common.file_lock import locked
from backend.storage.path_io import (
    atomic_write_csv,
    data_digest,
    data_exists,
    read_dataset_csv,
)

BOOKKEEPING_SUFFIXES = ("_month_complete", "_obs_count", "_last_obs_date")


def _build_snapshot():
    src = DATA / "model" / "oil_monthly_features.csv"
    rebuild = "Run python -m backend.analytics.pipeline.build_features first."
    if not data_exists(src):
        return f"The monthly features are missing. {rebuild}"
    meta = read_json(src.with_suffix(".meta.json"))
    if not isinstance(meta, dict) or meta.get("features_sha256") != data_digest(src):
        return f"Monthly feature metadata does not match the dataset fingerprint. {rebuild}"
    completeness = meta.get("completeness")
    if not isinstance(completeness, dict):
        return f"Monthly feature completeness mappings are missing. {rebuild}"

    df = read_dataset_csv(src)
    if "date" not in df.columns:
        return f"Missing date column in {src}"

    dates = pd.to_datetime(df["date"], errors="coerce")
    latest_model_date = dates.max()
    if pd.isna(latest_model_date):
        return f"No parseable dates in {src}"

    records = []
    for metric in df.columns:
        # Forward returns are training targets, not values available in a live
        # snapshot. They remain in the feature table and are intentionally omitted.
        if (
            metric == "date"
            or "_fwd_" in metric
            or metric.endswith(BOOKKEEPING_SUFFIXES)
        ):
            continue

        available = df[metric].notna() & dates.notna()
        if not available.any():
            records.append(
                {
                    "metric": metric,
                    "value": pd.NA,
                    "observation_date": pd.NaT,
                    "lag_months": pd.NA,
                }
            )
            continue

        candidates = df.loc[available, [metric]].copy()
        candidates["_date"] = dates.loc[available]
        latest = candidates.sort_values("_date").iloc[-1]
        observation_date = latest["_date"]
        # month_complete=False marks a month-to-date aggregate; blank means the metric
        # has no completeness flag (e.g. coverage-gated JODI values).
        flag = completeness.get(metric)
        month_complete, last_observation = pd.NA, pd.NA
        if flag and flag in df:
            month_complete = str(df.loc[latest.name, flag]) == "True"
            last_column = flag.removesuffix("_month_complete") + "_last_obs_date"
            if last_column in df:
                last_observation = df.loc[latest.name, last_column]
        lag_months = (
            (latest_model_date.year - observation_date.year) * 12
            + latest_model_date.month
            - observation_date.month
        )
        records.append(
            {
                "metric": metric,
                "value": latest[metric],
                "observation_date": observation_date,
                "lag_months": lag_months,
                "month_complete": month_complete,
                "source_last_observation_date": last_observation,
            }
        )

    row = pd.DataFrame.from_records(records)
    row["observation_date"] = pd.to_datetime(row["observation_date"]).dt.strftime(
        "%Y-%m-%d"
    )
    row["generated_at"] = utc_now()
    path = ROOT / "reports" / "latest_oil_snapshot.csv"
    atomic_write_csv(row, path)
    print(f"Latest model date: {latest_model_date:%Y-%m-%d}")
    print(row.to_string(index=False))
    print(f"\nSaved: {path}")


def main():
    with locked(DATA.parent, MODEL_PUBLICATION_LOCK):
        return _build_snapshot()


if __name__ == "__main__":
    if error := main():
        raise SystemExit(error)
