"""Semantic checks independent of the PortWatch feature builder and CSV checksums."""

import json
import warnings

import numpy as np
import pandas as pd

from backend.collectors.monitoring.portwatch_observations import (
    COLUMNS,
    METRICS,
    current_rows,
    coverage_for,
)
from backend.collectors.monitoring.official_store import utc_timestamp
from backend.storage.path_io import read_dataset_csv


def same_frame(actual, expected, name, keys, numeric=()):
    if set(actual.columns) != set(expected.columns) or len(actual) != len(expected):
        raise ValueError(name + ": schema/row coverage mismatch")
    if actual.duplicated(keys).any():
        raise ValueError(name + ": duplicate keys")
    actual = actual.sort_values(keys).reset_index(drop=True)
    expected = expected.sort_values(keys).reset_index(drop=True)
    for col in expected.columns:
        if col in numeric:
            a = pd.to_numeric(
                actual[col].replace("", float("nan")), errors="raise"
            ).to_numpy(dtype=float)
            b = pd.to_numeric(
                expected[col].replace("", float("nan")), errors="raise"
            ).to_numpy(dtype=float)
            if np.isinf(a).any() or not np.allclose(
                a, b, rtol=1e-7, atol=1e-8, equal_nan=True
            ):
                raise ValueError(f"{name}: invalid {col}")
        elif (
            not actual[col]
            .fillna("")
            .astype(str)
            .equals(expected[col].fillna("").astype(str))
        ):
            raise ValueError(f"{name}: invalid {col}")


def history(values, days, exclude_today=False):
    values = np.asarray(values, dtype=float)
    if exclude_today:
        values = np.r_[np.nan, values[:-1]]
    return np.lib.stride_tricks.sliding_window_view(
        np.r_[np.full(days - 1, np.nan), values], days
    )


def expected_features(current, computed):
    """NumPy calendar windows, independently checking pandas-built feature outputs."""
    df = pd.DataFrame(current)
    frames = []
    for (pid, field), group in df.groupby(["port_id", "source_field"]):
        series = pd.Series(
            pd.to_numeric(group["value"].replace("", np.nan)).to_numpy(),
            index=pd.to_datetime(group["date"]),
        ).sort_index()
        series = series.reindex(pd.date_range(series.index.min(), series.index.max()))
        values = series.to_numpy(dtype=float)
        out = pd.DataFrame({"value_1d": values})
        for days in (7, 30):
            inclusive = history(values, days)
            prior = history(values, days, True)
            avg, baseline = inclusive.mean(axis=1), prior.mean(axis=1)
            out[f"average_{days}d"] = avg
            out[f"change_vs_prior_{days}d"] = values - baseline
            out[f"pct_change_vs_prior_{days}d"] = (
                np.divide(
                    values,
                    baseline,
                    out=np.full(len(values), np.nan),
                    where=baseline != 0,
                )
                * 100
                - 100
            )
        prior = history(values, 365, True)
        count = np.isfinite(prior).sum(axis=1).astype(float)
        with warnings.catch_warnings():
            warnings.simplefilter(
                "ignore", RuntimeWarning
            )  # Empty early windows are expected.
            mean = np.nanmean(prior, axis=1)
            sd = np.nanstd(prior, axis=1, ddof=1)
        mean[count < 90] = np.nan
        sd[count < 90] = np.nan
        baseline_count = count.copy()
        baseline_count[np.arange(len(count)) < 89] = np.nan
        out["baseline_count"] = baseline_count
        out["baseline_mean"] = mean
        out["deviation_from_baseline"] = values - mean
        out["zscore_365d"] = np.divide(
            values - mean, sd, out=np.full(len(values), np.nan), where=sd > 0
        )
        rank = (prior < values[:, None]).sum(axis=1) + 0.5 * (
            prior == values[:, None]
        ).sum(axis=1)
        out["percentile_365d"] = np.divide(
            100 * rank,
            count,
            out=np.full(len(values), np.nan),
            where=(count >= 90) & np.isfinite(values),
        )
        out["date"] = series.index.strftime("%Y-%m-%d")
        out["port_id"], out["source_field"] = pid, field
        out["metric"], out["vessel_category"], out["unit"] = METRICS[field]
        out["computed_at"] = out["available_at"] = computed
        out["rule_version"] = "portwatch_features_v1"
        frames.append(out)
    return pd.concat(frames, ignore_index=True)


def expected_comparisons(current, config, computed):
    df = pd.DataFrame(current)
    df["value"] = pd.to_numeric(df["value"].replace("", np.nan))
    result = []
    for field, group in df.groupby("source_field"):
        dates = sorted(group["date"].unique())
        for c in config["comparisons"]:
            sides = []
            for members in (c["left"], c["right"]):
                values = [
                    group[group.port_id == pid]
                    .set_index("date")["value"]
                    .reindex(dates)
                    .to_numpy()
                    for pid in members
                ]
                sides.append(
                    np.asarray(values).sum(axis=0)
                )  # Missing member propagates NaN.
            left, right = sides
            out = pd.DataFrame(
                dict(
                    date=dates,
                    left_value=left,
                    right_value=right,
                    difference=left - right,
                    ratio=np.divide(
                        left, right, out=np.full(len(left), np.nan), where=right != 0
                    ),
                )
            )
            out["comparison"], out["source_field"], out["unit"] = (
                c["name"],
                field,
                METRICS[field][2],
            )
            out["left_ports_json"], out["right_ports_json"] = (
                json.dumps(c["left"]),
                json.dumps(c["right"]),
            )
            out["computed_at"] = out["available_at"] = computed
            out["rule_version"] = "portwatch_comparisons_v1"
            result.append(out)
    columns = [
        "date",
        "left_value",
        "right_value",
        "difference",
        "ratio",
        "comparison",
        "source_field",
        "unit",
        "left_ports_json",
        "right_ports_json",
        "computed_at",
        "available_at",
        "rule_version",
    ]
    return (
        pd.concat(result, ignore_index=True)
        if result
        else pd.DataFrame(columns=columns)
    )


def validate_outputs(root, manifest, ledger):
    computed, config = manifest["computed_at"], manifest["config"]
    utc_timestamp(computed)
    current = current_rows(ledger, config)
    if any(utc_timestamp(r["available_at"]) > utc_timestamp(computed) for r in current):
        raise ValueError("Features predate input availability")

    def read(name):
        return read_dataset_csv(
            root / manifest["files"][name]["path"], dtype=str, keep_default_na=False
        )

    same_frame(
        read("port_activity_revisions"),
        pd.DataFrame(ledger, columns=COLUMNS),
        "Revision ledger",
        ["revision_id"],
    )
    same_frame(
        read("port_activity_daily"),
        pd.DataFrame(current, columns=COLUMNS),
        "Daily observations",
        ["record_id"],
    )
    coverage = coverage_for(current, config, computed)
    if coverage != manifest["coverage"]:
        raise ValueError("Manifest coverage disagrees with observations")
    same_frame(
        read("port_coverage"),
        pd.DataFrame([{"port_id": pid, **v} for pid, v in coverage.items()]),
        "Coverage",
        ["port_id"],
    )
    # Each port/day must contain each source field exactly once.
    daily = pd.DataFrame(current)
    if daily.duplicated(["port_id", "date", "source_field"]).any():
        raise ValueError("Duplicate daily metrics")
    expected = expected_features(current, computed)
    numeric = list(expected.select_dtypes(include="number").columns)
    same_frame(
        read("port_activity_features_daily"),
        expected,
        "Features",
        ["port_id", "source_field", "date"],
        numeric,
    )
    same_frame(
        read("saudi_port_comparisons_daily"),
        expected_comparisons(current, config, computed),
        "Comparisons",
        ["comparison", "source_field", "date"],
        ["left_value", "right_value", "difference", "ratio"],
    )
