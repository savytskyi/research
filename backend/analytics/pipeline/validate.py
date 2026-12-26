import sys
import pandas as pd
from backend.storage.path_io import data_exists, read_dataset_csv
from backend.common.common import CONFIG, DATA, ROOT, load_json
from backend.storage.path_io import atomic_write_csv
from backend.common.release_schedule import release_status
from backend.markets.pricing.spot_prices import CANONICAL_SPOT
from backend.markets.macro_market.us_data import clean_path

# Datasets consumed by pipeline/02-04 and asof/61. An integrity FAIL here blocks the
# model rebuild (exit 2); FAILs elsewhere are reported with exit 3. STALE (an overdue
# release) is a warning: the model is rebuilt and its metadata records the lag.
# Exit 3 (not 1) because Python exits 1 on an uncaught exception: a crash part-way
# through means later model-input checks never ran, so it must block the rebuild.
NON_MODEL_FAILURE_EXIT = 3
# PENDING: a dataset not collected yet (first synchronization, or its tier has not run). Not a failure: a model
# input still pending blocks the rebuild with exit 4, which the runner records as skipped, not failed.
MODEL_INPUTS_PENDING_EXIT = 4
REPORT_PATH = ROOT / "reports" / "data_quality_latest.csv"


def _report_crash(checks, exc):
    # Never leave the previous run's report in place after a crash: it would read as
    # this run's (passing) result.
    try:
        rows = checks + [
            {
                "dataset": "validation",
                "check": "completed",
                "status": "FAIL",
                "detail": f"crashed: {type(exc).__name__}: {exc}",
                "model_input": True,
            }
        ]
        atomic_write_csv(pd.DataFrame(rows), REPORT_PATH)
    except Exception as write_error:
        print(f"Could not write crash report: {write_error}", file=sys.stderr)


MODEL_INPUT_PREFIXES = ("jodi/", "eia/", "fred/", "cot/", "rigs/")


def _validate_jodi(add):
    # JODI source validation
    for kind in ("primary", "secondary"):
        p = DATA / "clean" / "jodi" / f"{kind}_all.csv"
        if not data_exists(p):
            add(f"jodi/{kind}", "exists", "PENDING", "not collected yet")
            continue
        df = read_dataset_csv(p, low_memory=False)
        required = [
            "REF_AREA",
            "TIME_PERIOD",
            "ENERGY_PRODUCT",
            "FLOW_BREAKDOWN",
            "UNIT_MEASURE",
            "OBS_VALUE",
            "ASSESSMENT_CODE",
        ]
        miss = [c for c in required if c not in df.columns]
        add(f"jodi/{kind}", "schema", "PASS" if not miss else "FAIL", f"missing={miss}")
        if not miss:
            keys = [
                "REF_AREA",
                "TIME_PERIOD",
                "ENERGY_PRODUCT",
                "FLOW_BREAKDOWN",
                "UNIT_MEASURE",
            ]
            dups = int(df.duplicated(keys).sum())
            add(
                f"jodi/{kind}",
                "duplicate_keys",
                "PASS" if dups == 0 else "FAIL",
                str(dups),
            )
            bad_dates = int(
                pd.to_datetime(df["TIME_PERIOD"].astype(str) + "-01", errors="coerce")
                .isna()
                .sum()
            )
            add(
                f"jodi/{kind}",
                "parseable_dates",
                "PASS" if bad_dates == 0 else "FAIL",
                str(bad_dates),
            )
            numeric = pd.to_numeric(df["OBS_VALUE"], errors="coerce")
            numeric_count = int(numeric.notna().sum())
            add(
                f"jodi/{kind}",
                "numeric_values",
                "PASS" if numeric_count else "FAIL",
                f"non-null numeric={numeric_count:,}/{len(df):,}",
            )

    required_jodi = {
        "crude_production_kbd": "KBD",
        "crude_exports_kbd": "KBD",
        "crude_imports_kbd": "KBD",
        "crude_closing_stocks_kbbl": "KBBL",
        "crude_stock_change_kbbl": "KBBL",
        "crude_stock_change_kbd": "KBD",
        "crude_refinery_intake_kbd": "KBD",
        "total_products_demand_kbd": "KBD",
        "total_products_closing_stocks_kbbl": "KBBL",
    }
    for name, expected_unit in required_jodi.items():
        p = DATA / "clean" / "jodi" / f"{name}.csv"
        dataset = f"jodi/{name}"
        if not data_exists(p):
            add(dataset, "exists", "PENDING", f"not collected yet: {p}")
            continue
        df = read_dataset_csv(p, low_memory=False)
        if "OBS_VALUE" not in df.columns:
            add(dataset, "value_column", "FAIL", "missing OBS_VALUE")
        else:
            numeric = pd.to_numeric(df["OBS_VALUE"], errors="coerce")
            numeric_count = int(numeric.notna().sum())
            add(
                dataset,
                "numeric_values",
                "PASS" if numeric_count else "FAIL",
                str(numeric_count),
            )
        units = set(df.get("UNIT_MEASURE", pd.Series(dtype=str)).dropna().astype(str))
        add(
            dataset,
            "unit",
            "PASS" if units == {expected_unit} else "FAIL",
            str(sorted(units)),
        )


def _validate_eia(add, validate_dated_dataset):
    for name, cfg in load_json(CONFIG / "eia_series.json").items():
        dataset = f"eia/{name}"
        schedule = cfg.get("release_schedule", "eia_wpsr")
        df = validate_dated_dataset(
            dataset,
            DATA / "clean" / "eia" / f"{name}.csv",
            cfg.get("observation_column", "period"),
            "value",
            None if schedule == "eia_930" else schedule,
        )
        if df is not None:
            series = set(df.get("series", pd.Series(dtype=str)).dropna().astype(str))
            add(
                dataset,
                "series",
                "PASS" if series == {cfg["series_id"]} else "FAIL",
                str(sorted(series)),
            )
            units = set(df.get("units", pd.Series(dtype=str)).dropna().astype(str))
            expected = {cfg["expected_unit"]}
            add(
                dataset,
                "unit",
                "PASS" if units == expected else "FAIL",
                str(sorted(units)),
            )


def _validate_mysteel(add, validate_dated_dataset):
    # Mysteel is a normal collector in sync_all.py; validate absolute levels and units.
    mysteel_path = DATA / "clean" / "mysteel" / "china_products_weekly.csv"
    mysteel = validate_dated_dataset(
        "mysteel/china_products_weekly",
        mysteel_path,
        "period",
        "gasoline_inventory_tonnes",
        "mysteel_weekly",
    )
    if mysteel is not None:
        required = {
            "gasoline_inventory_tonnes",
            "diesel_inventory_tonnes",
            "combined_inventory_tonnes",
            "source_url",
            "published_at",
            "units",
            "country",
            "frequency",
        }
        missing = sorted(required - set(mysteel.columns))
        add(
            "mysteel/china_products_weekly",
            "schema",
            "FAIL" if missing else "PASS",
            str(missing),
        )
        if not missing:
            valid = True
            for product in ("gasoline", "diesel", "combined"):
                values = pd.to_numeric(
                    mysteel[f"{product}_inventory_tonnes"], errors="coerce"
                )
                valid = valid and bool(
                    (values.notna() & (values > 0) & (values < 2_000_000_000)).all()
                )
            add(
                "mysteel/china_products_weekly",
                "positive_absolute_inventory",
                "PASS" if valid else "FAIL",
                str(valid),
            )
            metadata = (
                mysteel.units.eq("metric_tonnes")
                & mysteel.country.eq("CN")
                & mysteel.frequency.eq("weekly")
            ).all()
            add(
                "mysteel/china_products_weekly",
                "metadata",
                "PASS" if metadata else "FAIL",
                "CN / weekly / metric_tonnes",
            )
            combined = (
                (
                    mysteel.gasoline_inventory_tonnes
                    + mysteel.diesel_inventory_tonnes
                    - mysteel.combined_inventory_tonnes
                )
                .abs()
                .lt(0.01)
                .all()
            )
            add(
                "mysteel/china_products_weekly",
                "combined_sum",
                "PASS" if combined else "FAIL",
                str(combined),
            )


def _validate_gacc(add, add_release_check):
    # Customs monthly quantities remain independent of JODI and weekly Mysteel.
    gacc_path = DATA / "clean" / "gacc" / "china_petroleum_trade_monthly.csv"
    if not data_exists(gacc_path):
        add(
            "gacc/china_petroleum_trade_monthly",
            "exists",
            "PENDING",
            "not collected yet",
        )
    else:
        gacc = read_dataset_csv(gacc_path)
        required = {
            "series",
            "period",
            "value",
            "units",
            "canonical_unit",
            "country",
            "frequency",
            "derivation",
            "source_url",
        }
        missing = sorted(required - set(gacc.columns))
        add("gacc", "schema", "FAIL" if missing else "PASS", str(missing))
        if not missing:
            duplicates = int(gacc.duplicated(["series", "period"]).sum())
            add(
                "gacc",
                "duplicate_keys",
                "PASS" if duplicates == 0 else "FAIL",
                str(duplicates),
            )
            values = pd.to_numeric(gacc.value, errors="coerce")
            valid = bool(
                (values.notna() & (values >= 0) & (values < 2_000_000_000)).all()
            )
            add(
                "gacc",
                "physical_monthly_quantities",
                "PASS" if valid else "FAIL",
                str(valid),
            )
            dates = pd.to_datetime(gacc.period, errors="coerce")
            valid_dates = bool((dates.notna() & dates.dt.day.eq(1)).all())
            add(
                "gacc",
                "monthly_dates",
                "PASS" if valid_dates else "FAIL",
                str(valid_dates),
            )
            meta = (
                gacc.units.eq("metric_tonnes")
                & gacc.canonical_unit.eq("metric_tonnes")
                & gacc.country.eq("CN")
                & gacc.frequency.eq("monthly")
            ).all()
            add(
                "gacc",
                "metadata",
                "PASS" if meta else "FAIL",
                "CN / monthly / metric_tonnes",
            )
            methods = set(gacc.derivation)
            add(
                "gacc",
                "monthly_provenance",
                "PASS"
                if methods <= {"reported_monthly", "january_ytd", "ytd_difference"}
                else "FAIL",
                str(sorted(methods)),
            )
            for series in [
                "CRUDE_OIL_IMPORTS",
                "REFINED_PRODUCTS_IMPORTS",
                "REFINED_PRODUCTS_EXPORTS",
                "DIESEL_EXPORTS",
                "GASOLINE_EXPORTS",
                "JET_FUEL_EXPORTS",
            ]:
                selected = gacc[gacc.series.eq("CHINA_" + series)]
                if len(selected):
                    add_release_check(
                        "gacc/" + series,
                        "gacc_monthly",
                        pd.to_datetime(selected.period).max(),
                    )
                else:
                    add("gacc/" + series, "present", "FAIL", "no observations")


def _validate_us_macro(validate_dated_dataset):
    for name, cfg in load_json(CONFIG / "fred_series.json").items():
        if cfg.get("collect") is False and name in CANONICAL_SPOT:
            # Frozen FRED duplicate: validate the canonical EIA series the model now reads.
            dataset, series_id, _ = CANONICAL_SPOT[name]
            validate_dated_dataset(
                f"eia/{dataset}",
                DATA / "clean" / "eia" / f"{dataset}.csv",
                "period",
                "value",
                "fred_daily",
                cfg.get("stale_after_days", 120),
            )
            continue
        if not cfg.get("publisher"):
            continue  # The legacy edition is frozen.
        validate_dated_dataset(
            f"us_macro/{name}",
            clean_path(DATA.parent, name, cfg),
            "observation_date",
            cfg["series_id"],
            "fred_daily" if cfg["frequency"] == "daily" else None,
            cfg.get("stale_after_days", 120),
        )


def _validate_cot(add, validate_dated_dataset):
    for name, cfg in load_json(CONFIG / "cftc_markets.json").items():
        dataset = f"cot/{name}"
        df = validate_dated_dataset(
            dataset,
            DATA / "clean" / "cftc" / f"{name}.csv",
            "observation_date",
            "managed_money_net",
            "cftc_cot" if cfg["source"] == "CFTC" else "ice_cot",
        )
        if df is not None:
            from backend.common.cot import missing_positions

            gaps = missing_positions(df["observation_date"], cfg["source"] == "ICE")
            add(
                dataset,
                "scheduled_reports",
                "WARN" if gaps else "PASS",
                f"Missing scheduled positions: {gaps[:10]}",
            )
            sources = set(df.get("source", pd.Series(dtype=str)).dropna().astype(str))
            add(
                dataset,
                "source",
                "PASS" if sources == {cfg["source"]} else "FAIL",
                str(sorted(sources)),
            )
            required = {
                "open_interest",
                "producer_merchant_net",
                "swap_dealer_net",
                "managed_money_net_pct_oi",
                "downloaded_at",
                "available_date",
                "availability_quality",
            }
            missing = sorted(required - set(df.columns))
            add(
                dataset,
                "schema",
                "PASS" if not missing else "FAIL",
                f"missing={missing}",
            )
            if not missing:
                observation = pd.to_datetime(df["observation_date"], errors="coerce")
                available = pd.to_datetime(df["available_date"], errors="coerce")
                invalid = int((available < observation).fillna(False).sum())
                add(
                    dataset,
                    "availability_not_before_observation",
                    "PASS" if invalid == 0 else "FAIL",
                    str(invalid),
                )


def _validate_rigs(add, validate_dated_dataset):
    rig_dataset = "rigs/us_rig_count_weekly"
    rigs = validate_dated_dataset(
        rig_dataset,
        DATA / "clean" / "rigs" / "us_rig_count_weekly.csv",
        "observation_date",
        "total_rigs",
        "baker_hughes",
    )
    if rigs is not None:
        required = {
            "oil_rigs",
            "gas_rigs",
            "misc_rigs",
            "release_date",
            "component_residual_rigs",
            "available_date",
            "downloaded_at",
            "availability_quality",
        }
        missing = sorted(required - set(rigs.columns))
        add(
            rig_dataset,
            "schema",
            "PASS" if not missing else "FAIL",
            f"missing={missing}",
        )
        if not missing:
            total = pd.to_numeric(rigs["total_rigs"], errors="coerce")
            components = (
                rigs[["oil_rigs", "gas_rigs", "misc_rigs"]]
                .apply(pd.to_numeric, errors="coerce")
                .sum(axis=1, min_count=3)
            )
            mismatches = int(total.ne(components).fillna(True).sum())
            residual = pd.to_numeric(rigs["component_residual_rigs"], errors="coerce")
            residual_correct = int(total.ne(components + residual).fillna(True).sum())
            add(
                rig_dataset,
                "components_account_for_total",
                "PASS" if residual_correct == 0 else "FAIL",
                f"unexplained={residual_correct}",
            )
            add(
                rig_dataset,
                "source_component_mismatches",
                "PASS" if mismatches == 0 else "WARN",
                str(mismatches),
            )
            dates = pd.to_datetime(rigs["observation_date"], errors="coerce")
            releases = pd.to_datetime(rigs["release_date"], errors="coerce")
            mismatches = int(dates.ne(releases).fillna(True).sum())
            add(
                rig_dataset,
                "release_matches_report_date",
                "PASS" if mismatches == 0 else "FAIL",
                str(mismatches),
            )


def _validate_jodi_release(add_release_check):
    # JODI latest reported month (any country) against the JODI release calendar.
    for kind in ("primary", "secondary"):
        p = DATA / "clean" / "jodi" / f"{kind}_all.csv"
        if data_exists(p):
            periods = pd.to_datetime(
                read_dataset_csv(p, usecols=["TIME_PERIOD"]).TIME_PERIOD.astype(str)
                + "-01",
                errors="coerce",
            )
            if periods.notna().any():
                add_release_check(f"jodi/{kind}", "jodi_monthly", periods.max())


def _write_report(checks):
    out = pd.DataFrame(checks)
    path = REPORT_PATH
    atomic_write_csv(out, path)
    print(out.to_string(index=False))
    print(f"\nSaved: {path}")
    stale = out[out["status"] == "STALE"]
    if len(stale):
        print(
            f"\nWARNING: {len(stale)} dataset(s) have an overdue release: "
            + ", ".join(stale["dataset"])
        )
    pending = out[out["status"] == "PENDING"]
    if len(pending):
        print(
            f"\nPENDING: {len(pending)} dataset(s) not collected yet: "
            + ", ".join(pending["dataset"])
        )
    failures = out[out["status"] == "FAIL"]
    if failures["model_input"].any():
        return 2
    if pending["model_input"].any():
        print(
            "model inputs not collected yet: "
            + ", ".join(pending[pending["model_input"]]["dataset"])
        )
        return MODEL_INPUTS_PENDING_EXIT
    if len(failures):
        return NON_MODEL_FAILURE_EXIT

    return 0


def _validate(checks):
    context_inputs = {
        f"fred/{name}"
        for name, cfg in load_json(CONFIG / "fred_series.json").items()
        if cfg.get("model_input") is False
    } | {
        f"eia/{name}"
        for name, cfg in load_json(CONFIG / "eia_series.json").items()
        if "model_column" not in cfg
    }

    def add(dataset, check, status, detail):
        checks.append(
            {
                "dataset": dataset,
                "check": check,
                "status": status,
                "detail": detail,
                "model_input": dataset.startswith(MODEL_INPUT_PREFIXES)
                and dataset not in context_inputs,
            }
        )

    def add_release_check(dataset, schedule, latest_date):
        release = release_status(schedule, latest_date)
        status = {"current": "PASS", "awaiting": "PASS", "overdue": "STALE"}[
            release["state"]
        ]
        add(
            dataset,
            "release_schedule",
            status,
            f"latest={pd.Timestamp(latest_date):%Y-%m-%d}; next={release['next_observation']} "
            f"{release['state']} (expected {release['expected_at']}); {release['rule']}",
        )

    _validate_jodi(add)

    def validate_dated_dataset(
        dataset, path, date_col, value_col, schedule, stale_after_days=120
    ):
        if not data_exists(path):
            add(dataset, "exists", "PENDING", f"not collected yet: {path}")
            return None
        df = read_dataset_csv(path, low_memory=False)
        if date_col not in df.columns:
            add(dataset, "date_column", "FAIL", f"missing {date_col}")
            return df
        dates = pd.to_datetime(df[date_col], errors="coerce")
        add(
            dataset,
            "parseable_dates",
            "PASS" if dates.notna().all() else "FAIL",
            f"bad={dates.isna().sum()}",
        )
        duplicates = int(df[date_col].duplicated().sum())
        add(
            dataset,
            "duplicate_dates",
            "PASS" if duplicates == 0 else "FAIL",
            str(duplicates),
        )
        if value_col not in df.columns:
            add(dataset, "value_column", "FAIL", f"missing {value_col}")
        else:
            numeric_count = int(
                pd.to_numeric(df[value_col], errors="coerce").notna().sum()
            )
            add(
                dataset,
                "numeric_values",
                "PASS" if numeric_count else "FAIL",
                str(numeric_count),
            )
        if len(dates.dropna()):
            if schedule:
                add_release_check(dataset, schedule, dates.max())
            else:
                age = (
                    pd.Timestamp.now().normalize()
                    - (dates.max() + pd.offsets.MonthEnd(0))
                ).days
                add(
                    dataset,
                    "observation_age",
                    "STALE" if age > stale_after_days else "PASS",
                    f"{age} days since period end; threshold={stale_after_days}; publication schedule unverified",
                )
        return df

    _validate_eia(add, validate_dated_dataset)

    _validate_mysteel(add, validate_dated_dataset)

    _validate_gacc(add, add_release_check)

    _validate_us_macro(validate_dated_dataset)

    _validate_cot(add, validate_dated_dataset)

    _validate_rigs(add, validate_dated_dataset)

    _validate_jodi_release(add_release_check)

    return _write_report(checks)


def main():
    checks = []
    try:
        return _validate(checks)
    except Exception as exc:
        _report_crash(checks, exc)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
