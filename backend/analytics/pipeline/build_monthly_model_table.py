"""
Build ONE transparent monthly model input table.

This script does not forecast anything. It only joins and aggregates source data,
with explicit column names and coverage counts so you can inspect every number.
"""

import json
import os
import pandas as pd
from backend.storage.path_io import (
    atomic_write_csv,
    data_digest,
    data_exists,
    data_mtime,
    read_dataset_csv,
)
from backend.common.common import (
    CONFIG,
    DATA,
    atomic_write_json,
    load_json,
    print_summary,
    utc_now,
)
from backend.common.file_lock import locked
from backend.common.release_schedule import release_status
from backend.common.jodi_coverage import jodi_coverage, reported_rows
from backend.common.jodi_coverage import thresholds as jodi_thresholds
from backend.markets.pricing.spot_prices import CANONICAL_SPOT, spot_path, spot_series


from backend.markets.macro_market.us_data import STEP as US_MACRO_STEP


MODEL_PUBLICATION_LOCK = "monthly_model_table"
COT_FIELDS = {
    "open_interest": "open_interest_month_end",
    "managed_money_net": "managed_money_net_month_end",
    "managed_money_net_pct_oi": "managed_money_net_pct_oi_month_end",
    "managed_money_net_z3y": "managed_money_net_z3y_month_end",
    "producer_merchant_net": "producer_merchant_net_month_end",
    "swap_dealer_net": "swap_dealer_net_month_end",
}
RIG_FIELDS = {
    "total_rigs": "baker_hughes_us_total_rigs_weekly_avg",
    "oil_rigs": "baker_hughes_us_oil_rigs_weekly_avg",
    "gas_rigs": "baker_hughes_us_gas_rigs_weekly_avg",
    "misc_rigs": "baker_hughes_us_misc_rigs_weekly_avg",
}


def expected_completeness(columns):
    """Completeness flags required by the source series present in the model."""
    eia = load_json(CONFIG / "eia_series.json")
    individual = ["brent_usd_bbl", "wti_usd_bbl", "broad_usd_index"]
    individual += [cfg["model_column"] for cfg in eia.values() if "model_column" in cfg]
    flags = {column: f"{column}_month_complete" for column in individual}
    for prefix in ("cftc_wti", "ice_brent"):
        flags.update(
            (f"{prefix}_{field}", f"{prefix}_month_complete")
            for field in COT_FIELDS.values()
        )
    flags.update(
        (column, "baker_hughes_us_month_complete") for column in RIG_FIELDS.values()
    )
    return {column: flags[column] for column in columns if column in flags}


def required_clean_sources():
    paths = [
        DATA / "clean" / "jodi" / "crude_production_kbd.csv",
        DATA / "clean" / "jodi" / "crude_exports_kbd.csv",
        DATA / "clean" / "jodi" / "crude_imports_kbd.csv",
        DATA / "clean" / "jodi" / "total_products_demand_kbd.csv",
    ]
    paths += [
        DATA / "clean" / "eia" / f"{name}.csv"
        for name, cfg in load_json(CONFIG / "eia_series.json").items()
        if "model_column" in cfg
    ]
    paths += [
        spot_path(None, name, DATA)
        if name in CANONICAL_SPOT
        else DATA / "clean" / "us_macro" / f"{name}.csv"
        for name, cfg in load_json(CONFIG / "fred_series.json").items()
        if cfg.get("model_input", True)
        and (name in CANONICAL_SPOT or cfg.get("publisher"))
    ]
    paths += [
        DATA / "clean" / "cftc" / f"{name}.csv"
        for name in load_json(CONFIG / "cftc_markets.json")
    ]
    paths.append(DATA / "clean" / "rigs" / "us_rig_count_weekly.csv")
    return paths


def month_coverage(completeness, dates, observed, prefix, value_columns):
    """Per-month observation count, last observation date and completeness flag.

    The current month is aggregated from the observations published so far. A month
    is complete only once the source has an observation dated after its month end:
    releases are sequential, so every observation dated within the month is then in.
    """
    observed_dates = dates[observed & dates.notna()]
    latest = observed_dates.max()
    months = observed_dates.dt.to_period("M").dt.start_time
    count = observed_dates.groupby(months).size()
    last = observed_dates.groupby(months).max()
    complete = pd.Series(
        (count.index + pd.offsets.MonthEnd(0)) < latest, index=count.index
    )
    for column in value_columns:
        completeness[column] = f"{prefix}_month_complete"
    return [
        count.rename(f"{prefix}_obs_count").to_frame(),
        last.dt.strftime("%Y-%m-%d").rename(f"{prefix}_last_obs_date").to_frame(),
        complete.rename(f"{prefix}_month_complete").to_frame(),
    ]


def month_complete(value):
    return bool(pd.notna(value) and value)


def publisher_monthly(completeness, name, outname, how="mean"):
    p = DATA / "clean" / "us_macro" / f"{name}.csv"
    if not data_exists(p):
        return None
    df = read_dataset_csv(p)
    df["date"] = pd.to_datetime(df["observation_date"], errors="coerce")
    valcols = [
        c for c in df.columns if c not in ("observation_date", "date", "first_seen_at")
    ]
    if not valcols:
        return None
    v = valcols[0]
    df[v] = pd.to_numeric(df[v], errors="coerce")
    s = df.set_index("date")[v]
    m = s.resample("MS").mean() if how == "mean" else s.resample("MS").last()
    return [
        m.rename(outname).to_frame(),
        *month_coverage(completeness, df["date"], df[v].notna(), outname, [outname]),
    ]


def spot_monthly(completeness, name, outname):
    """WTI/Brent from the canonical EIA spot series (lib/spot_prices.py), not the frozen FRED copy."""
    s = spot_series(None, name, DATA)
    if s is None:
        return None
    m = s.resample("MS").mean()
    dates = pd.Series(s.index)
    return [
        m.rename(outname).to_frame(),
        *month_coverage(
            completeness, dates, pd.Series(s.notna().to_numpy()), outname, [outname]
        ),
    ]


def eia_monthly(completeness, name, outname, how="mean"):
    p = DATA / "clean" / "eia" / f"{name}.csv"
    if not data_exists(p):
        return None
    df = read_dataset_csv(p)
    df["date"] = pd.to_datetime(df["period"], errors="coerce")
    # Native EIA v2 data routes return the requested field as `value`.
    if "value" not in df.columns:
        candidates = [
            c
            for c in df.columns
            if c not in ("period", "date", "series", "series-description", "units")
        ]
        if not candidates:
            return None
        v = candidates[0]
    else:
        v = "value"
    df[v] = pd.to_numeric(df[v], errors="coerce")
    s = df.set_index("date")[v]
    m = s.resample("MS").mean() if how == "mean" else s.resample("MS").last()
    # "_month_end" columns take the last weekly report dated within the month;
    # <column>_last_obs_date records which week that was.
    return [
        m.rename(outname).to_frame(),
        *month_coverage(completeness, df["date"], df[v].notna(), outname, [outname]),
    ]


def cot_monthly(completeness, name, prefix):
    path = DATA / "clean" / "cftc" / f"{name}.csv"
    df = read_dataset_csv(path, low_memory=False)
    df["date"] = pd.to_datetime(df["observation_date"], errors="coerce")
    out = []
    for source_column, field in COT_FIELDS.items():
        if source_column not in df.columns:
            continue
        values = pd.to_numeric(df[source_column], errors="coerce")
        monthly = values.set_axis(df["date"]).resample("MS").last()
        out.append(monthly.rename(f"{prefix}_{field}").to_frame())
    observed = pd.to_numeric(df["managed_money_net"], errors="coerce").notna()
    from backend.common.cot import missing_positions

    coverage = month_coverage(
        completeness, df["date"], observed, prefix, [frame.columns[0] for frame in out]
    )
    for gap in missing_positions(
        df.loc[observed, "observation_date"], name == "brent_ice"
    ):
        month = pd.Timestamp(gap[:7] + "-01")
        if month in coverage[-1].index:
            coverage[-1].loc[month, f"{prefix}_month_complete"] = False
    out += coverage
    return out


def rig_monthly(completeness):
    path = DATA / "clean" / "rigs" / "us_rig_count_weekly.csv"
    df = read_dataset_csv(path, low_memory=False)
    df["date"] = pd.to_datetime(df["observation_date"], errors="coerce")
    out = []
    for source_column, output_column in RIG_FIELDS.items():
        values = pd.to_numeric(df[source_column], errors="coerce")
        monthly = values.set_axis(df["date"]).resample("MS").mean()
        out.append(monthly.rename(output_column).to_frame())
    observed = pd.to_numeric(df["total_rigs"], errors="coerce").notna()
    out += month_coverage(
        completeness, df["date"], observed, "baker_hughes_us", RIG_FIELDS.values()
    )
    return out


def jodi_country_series(filename, flow_prefix, countries=None):
    p = DATA / "clean" / "jodi" / f"{filename}.csv"
    if not data_exists(p):
        return []
    df = read_dataset_csv(p, low_memory=False)
    df["date"] = pd.to_datetime(df["TIME_PERIOD"].astype(str) + "-01", errors="coerce")
    df["OBS_VALUE"] = pd.to_numeric(df["OBS_VALUE"], errors="coerce")
    out = []
    if countries:
        for code, label in countries.items():
            s = (
                df[df["REF_AREA"] == code]
                .groupby("date")["OBS_VALUE"]
                .sum(min_count=1)
                .rename(f"{flow_prefix}_{label}")
                .to_frame()
            )
            out.append(s)
    return out


def _with_suffix(name, suffix):
    return name[:-4] + suffix + "_kbd" if name.endswith("_kbd") else name + suffix


def _replace_count_suffix(name, suffix):
    if not name.endswith("_count"):
        raise ValueError(f"Expected a _count column name, got {name}")
    return name[: -len("_count")] + suffix


def jodi_global(
    filename, value_name, coverage_name, min_coverage_ratio, min_volume_ratio
):
    p = DATA / "clean" / "jodi" / f"{filename}.csv"
    if not data_exists(p):
        return []
    df = reported_rows(read_dataset_csv(p, low_memory=False))
    if df.empty:
        return []
    df["date"] = pd.to_datetime(df["TIME_PERIOD"] + "-01")
    df["ASSESSMENT_CODE"] = pd.to_numeric(df["ASSESSMENT_CODE"], errors="coerce")
    panel = df.pivot(index="date", columns="REF_AREA", values="OBS_VALUE").sort_index()
    value = panel.sum(axis=1, min_count=1)
    gate = jodi_coverage(panel, min_coverage_ratio, min_volume_ratio)
    coverage = gate["reporting"]
    coverage_reference = gate["reference"]
    coverage_ratio = gate["count_ratio"]
    coverage_complete = gate["complete"]

    previous = panel.reindex(panel.index - pd.offsets.MonthBegin(1)).set_axis(
        panel.index
    )
    common_mask = panel.notna() & previous.notna()
    common_mom = panel.sub(previous).sum(axis=1, min_count=1)
    common_count = common_mask.sum(axis=1)

    code1_count = df[df["ASSESSMENT_CODE"] == 1].groupby("date").size()
    unassessed_count = df[df["ASSESSMENT_CODE"] == 3].groupby("date").size()
    code1_share = code1_count.reindex(coverage.index, fill_value=0).div(
        coverage.replace(0, pd.NA)
    )
    unassessed_share = unassessed_count.reindex(coverage.index, fill_value=0).div(
        coverage.replace(0, pd.NA)
    )

    return [
        value.rename(value_name).to_frame(),
        coverage.rename(coverage_name).to_frame(),
        coverage_reference.rename(
            _replace_count_suffix(coverage_name, "_reference_count")
        ).to_frame(),
        coverage_ratio.rename(
            _replace_count_suffix(coverage_name, "_ratio")
        ).to_frame(),
        gate["volume_ratio"]
        .rename(
            coverage_name.replace("reporting_country_count", "reporting_volume_ratio")
        )
        .to_frame(),
        coverage_complete.rename(
            _replace_count_suffix(coverage_name, "_complete")
        ).to_frame(),
        # Typical volume of countries silent for over 12 months: excluded from the sum.
        gate["nonreporting_volume"]
        .rename(
            coverage_name.replace(
                "reporting_country_count", "nonreporting_reference_kbd"
            )
        )
        .to_frame(),
        value.where(coverage_complete)
        .rename(_with_suffix(value_name, "_coverage_gated"))
        .to_frame(),
        common_mom.rename(
            _with_suffix(value_name, "_common_country_mom_change")
        ).to_frame(),
        common_count.rename(
            coverage_name.replace("reporting_country_count", "common_country_mom_count")
        ).to_frame(),
        code1_share.rename(
            coverage_name.replace("reporting_country_count", "assessment_code_1_share")
        ).to_frame(),
        unassessed_share.rename(
            coverage_name.replace("reporting_country_count", "unassessed_share")
        ).to_frame(),
    ]


COUNTRIES = {
    "SA": "saudi",
    "RU": "russia",
    "US": "us",
    "CN": "china",
    "IN": "india",
    "AE": "uae",
    "IQ": "iraq",
    "IR": "iran",
    "CA": "canada",
    "BR": "brazil",
    "NO": "norway",
}


def build_inputs(failed_steps):
    """Per-input provenance: latest observation, release state, and refresh failure."""

    def latest(path, column, monthly=False):
        frame = read_dataset_csv(path, low_memory=False)
        values = frame[column].astype(str) + ("-01" if monthly else "")
        return pd.to_datetime(values, errors="coerce").max()

    sources = []
    for name, cfg in load_json(CONFIG / "eia_series.json").items():
        if "model_column" not in cfg:
            continue
        sources.append(
            (
                f"eia/{name}",
                DATA / "clean" / "eia" / f"{name}.csv",
                "period",
                False,
                cfg.get("release_schedule", "eia_wpsr"),
                ["eia/90_sync_all_eia.py"],
            )
        )
    for name, cfg in load_json(CONFIG / "fred_series.json").items():
        if not cfg.get("model_input", True):
            continue
        if name in CANONICAL_SPOT:
            dataset = CANONICAL_SPOT[name][0]
            sources.append(
                (
                    f"eia/{dataset}",
                    spot_path(None, name, DATA),
                    "period",
                    False,
                    "fred_daily",
                    ["pricing/sync.py"],
                )
            )
            continue
        if not cfg.get("publisher"):
            continue
        sources.append(
            (
                f"us_macro/{name}",
                DATA / "clean" / "us_macro" / f"{name}.csv",
                "observation_date",
                False,
                "fred_daily",
                [US_MACRO_STEP],
            )
        )
    sources.append(
        (
            "cot/cl_nymex",
            DATA / "clean" / "cftc" / "cl_nymex.csv",
            "observation_date",
            False,
            "cftc_cot",
            ["cftc/40_sync_disaggregated.py", "cftc/41_cl_nymex.py"],
        )
    )
    sources.append(
        (
            "cot/brent_ice",
            DATA / "clean" / "cftc" / "brent_ice.csv",
            "observation_date",
            False,
            "ice_cot",
            ["cftc/42_brent_ice.py"],
        )
    )
    sources.append(
        (
            "rigs/us_rig_count_weekly",
            DATA / "clean" / "rigs" / "us_rig_count_weekly.csv",
            "observation_date",
            False,
            "baker_hughes",
            [],
        )
    )
    for name, steps in [
        (
            "crude_production_kbd",
            ["jodi/01_sync_primary.py", "jodi/10_crude_production.py"],
        ),
        ("crude_exports_kbd", ["jodi/01_sync_primary.py", "jodi/11_crude_exports.py"]),
        ("crude_imports_kbd", ["jodi/01_sync_primary.py", "jodi/12_crude_imports.py"]),
        (
            "total_products_demand_kbd",
            ["jodi/02_sync_secondary.py", "jodi/16_total_products_demand.py"],
        ),
    ]:
        sources.append(
            (
                f"jodi/{name}",
                DATA / "clean" / "jodi" / f"{name}.csv",
                "TIME_PERIOD",
                True,
                "jodi_monthly",
                steps,
            )
        )

    inputs = []
    for dataset, path, column, monthly, schedule, steps in sources:
        observed = latest(path, column, monthly)
        release = release_status(schedule, observed) if pd.notna(observed) else None
        inputs.append(
            {
                "dataset": dataset,
                "latest_observation": None
                if pd.isna(observed)
                else observed.strftime("%Y-%m-%d"),
                "release_state": release["state"] if release else None,
                "next_release_expected_at": release["expected_at"] if release else None,
                "collector_failed_this_run": any(
                    step in failed_steps for step in steps
                ),
                "file_modified_at": pd.Timestamp(
                    data_mtime(path), unit="s", tz="UTC"
                ).isoformat(),
            }
        )
    return inputs


def main():
    missing_sources = [p for p in required_clean_sources() if not data_exists(p)]
    if missing_sources:
        missing = "\n".join(f" - {p}" for p in missing_sources)
        return (
            "Required source datasets are missing; refusing to build a partial model table:\n"
            + missing
        )

    # Value column -> its source's month-complete flag in the build metadata.
    completeness = {}
    min_coverage_ratio, min_volume_coverage_ratio = jodi_thresholds(
        load_json(CONFIG / "settings.json")
    )

    parts = []
    for x in [
        spot_monthly(completeness, "brent_daily", "brent_usd_bbl"),
        spot_monthly(completeness, "wti_daily", "wti_usd_bbl"),
        publisher_monthly(completeness, "broad_usd_index_daily", "broad_usd_index"),
    ]:
        if x is not None:
            parts += x

    for name, cfg in load_json(CONFIG / "eia_series.json").items():
        if "model_column" not in cfg:
            continue
        frames = eia_monthly(
            completeness,
            name,
            cfg["model_column"],
            cfg.get("monthly_aggregation", "mean"),
        )
        if frames is not None:
            parts += frames

    parts += cot_monthly(completeness, "cl_nymex", "cftc_wti")
    parts += cot_monthly(completeness, "brent_ice", "ice_brent")
    parts += rig_monthly(completeness)

    parts += jodi_global(
        "crude_production_kbd",
        "jodi_global_crude_production_kbd",
        "jodi_crude_production_reporting_country_count",
        min_coverage_ratio,
        min_volume_coverage_ratio,
    )
    parts += jodi_global(
        "total_products_demand_kbd",
        "jodi_global_total_products_demand_kbd",
        "jodi_total_products_demand_reporting_country_count",
        min_coverage_ratio,
        min_volume_coverage_ratio,
    )

    parts += jodi_country_series(
        "crude_production_kbd", "jodi_crude_production_kbd", COUNTRIES
    )
    parts += jodi_country_series(
        "crude_exports_kbd",
        "jodi_crude_exports_kbd",
        {
            k: v
            for k, v in COUNTRIES.items()
            if k in ["SA", "RU", "AE", "IQ", "IR", "US", "CA", "BR", "NO"]
        },
    )
    parts += jodi_country_series(
        "crude_imports_kbd",
        "jodi_crude_imports_kbd",
        {k: v for k, v in COUNTRIES.items() if k in ["CN", "IN", "US"]},
    )
    parts += jodi_country_series(
        "total_products_demand_kbd",
        "jodi_total_products_demand_kbd",
        {k: v for k, v in COUNTRIES.items() if k in ["CN", "IN", "US"]},
    )

    if not parts:
        return "No source datasets available. Run collectors first."

    master = pd.concat(parts, axis=1, sort=False).sort_index()
    master.index.name = "date"

    # Transparent derived columns: no hidden model logic.
    if {
        "jodi_global_crude_production_kbd",
        "jodi_global_total_products_demand_kbd",
    } <= set(master.columns):
        master["simple_balance_kbd"] = (
            master["jodi_global_crude_production_kbd"]
            - master["jodi_global_total_products_demand_kbd"]
        )
        # WARNING: crude production vs total-products demand is a proxy, not a full IEA-style liquids balance.

    gated_production = "jodi_global_crude_production_coverage_gated_kbd"
    gated_demand = "jodi_global_total_products_demand_coverage_gated_kbd"
    if {gated_production, gated_demand} <= set(master.columns):
        master["simple_balance_coverage_gated_kbd"] = (
            master[gated_production] - master[gated_demand]
        )

    if "brent_usd_bbl" in master:
        # Month-to-date Brent remains a valid feature. A forward monthly target is
        # populated only when its target month has a complete set of source data.
        # Use the completeness evidence calculated from the same observations as the mean.
        brent_month_complete = (
            master.get(
                "brent_usd_bbl_month_complete", pd.Series(False, index=master.index)
            )
            .eq(True)
            .fillna(False)
        )
        master["brent_observation_month_complete"] = brent_month_complete
        master["brent_return_1m_pct"] = (
            master["brent_usd_bbl"].pct_change(fill_method=None) * 100
        )
        for horizon in (1, 3):
            future = master["brent_usd_bbl"].shift(-horizon)
            target_complete = (
                brent_month_complete.shift(-horizon, fill_value=False)
                & master["brent_usd_bbl"].notna()
                & future.notna()
            )
            prefix = f"brent_return_fwd_{horizon}m"
            master[f"{prefix}_target_date"] = master.index + pd.DateOffset(
                months=horizon
            )
            master[f"{prefix}_target_complete"] = target_complete
            master[f"{prefix}_pct"] = (
                future.div(master["brent_usd_bbl"]).sub(1).mul(100)
            ).where(target_complete)

    required_columns = {
        "brent_usd_bbl",
        "wti_usd_bbl",
        "broad_usd_index",
        "eia_us_crude_production_weekly_avg",
        "eia_us_commercial_crude_stocks_month_end",
        "eia_us_gasoline_product_supplied_weekly_avg",
        "cftc_wti_managed_money_net_month_end",
        "ice_brent_managed_money_net_month_end",
        "baker_hughes_us_oil_rigs_weekly_avg",
        "brent_return_fwd_1m_pct",
    }
    missing_columns = sorted(required_columns - set(master.columns))
    if missing_columns:
        return f"Required model columns are missing; refusing partial output: {missing_columns}"

    out = master.reset_index()
    path = DATA / "model" / "oil_monthly_model_table.csv"
    failed_steps = json.loads(os.environ.get("SR_SYNC_FAILED_STEPS", "[]"))
    build = {
        "generated_at": utc_now(),
        "sync_started_at": os.environ.get("SR_SYNC_STARTED_AT"),
        "failed_collection_steps": failed_steps,
        "inputs": build_inputs(failed_steps),
        "completeness": completeness,
        # Columns whose latest row is a month-to-date aggregate.
        "partial_month": sorted(
            column
            for column, flag in completeness.items()
            if column in master
            and flag in master
            and pd.notna(master[column].iloc[-1])
            and not month_complete(master[flag].iloc[-1])
        ),
    }
    with locked(DATA.parent, MODEL_PUBLICATION_LOCK):
        atomic_write_csv(out, path)
        # A reader can detect a stale sidecar if publication stops after the table write.
        build["model_table_sha256"] = data_digest(path)
        atomic_write_json(build, path.with_suffix(".meta.json"))
    for item in build["inputs"]:
        if item["collector_failed_this_run"] or item["release_state"] == "overdue":
            reason = (
                "collector failed this run"
                if item["collector_failed_this_run"]
                else "next release overdue"
            )
            print(
                f"WARNING: {item['dataset']} latest {item['latest_observation']} ({reason})"
            )
    print_summary("MONTHLY MODEL TABLE", out, date_col="date")
    print(f"\nSaved: {path}")
    print(
        "\nIMPORTANT: simple_balance_kbd is a transparent proxy, not a complete global liquids balance."
    )


if __name__ == "__main__":
    if error := main():
        raise SystemExit(error)
