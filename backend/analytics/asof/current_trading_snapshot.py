"""Build today's source-level snapshot without creating historical backfill."""

import json
import os

import pandas as pd

from backend.storage.path_io import data_exists, read_dataset_csv
from backend.common.common import CONFIG, DATA, load_json, settings, utc_now  # noqa: E402
from backend.storage.path_io import atomic_write_csv  # noqa: E402
from backend.common.release_schedule import release_status  # noqa: E402
from backend.common.jodi_coverage import jodi_coverage as coverage_gate  # noqa: E402
from backend.common.jodi_coverage import reported_rows, thresholds  # noqa: E402
from backend.markets.energy import eia930
from backend.markets.energy.catalog import Catalog, NotPublished

from backend.markets.macro_market.us_data import (
    STEP as US_MACRO_STEP,
    clean_path,
    publisher,
)
from backend.markets.macro_market.us_data import STATE as US_MACRO_STATE

from backend.markets.pricing.spot_prices import CANONICAL_SPOT, spot_path  # noqa: E402


def _json_value(path, key):
    if not path.exists():
        return ""
    with open(path, "r", encoding="utf-8") as stream:
        return json.load(stream).get(key, "")


def _available_date(downloaded_at):
    value = pd.to_datetime(downloaded_at, utc=True, errors="coerce")
    return "" if pd.isna(value) else value.strftime("%Y-%m-%d")


def _first_seen(row, column="first_seen_at"):
    value = row.get(column, "")
    return "" if pd.isna(value) else str(value)


def main():
    as_of_timestamp = pd.Timestamp.now(tz="UTC")
    as_of_date = as_of_timestamp.date().isoformat()
    generated_at = utc_now()
    failed_steps = set(json.loads(os.environ.get("SR_SYNC_FAILED_STEPS", "[]")))
    rows = []

    def add(
        source,
        series,
        observation_date,
        release_date,
        available_date,
        downloaded_at,
        value,
        unit,
        availability_quality,
        *,
        schedule=None,
        steps=(),
        **extra,
    ):
        observation = pd.to_datetime(observation_date, errors="coerce")
        release = pd.to_datetime(release_date, errors="coerce")
        as_of = pd.Timestamp(as_of_date)
        # A gated monthly value can lag the newest reported month; the release calendar
        # must follow the newest month the source has published.
        reference = extra.pop("release_reference_period", None)
        calendar_date = (
            pd.Period(reference, freq="M").start_time if reference else observation
        )
        calendar = (
            release_status(schedule, calendar_date)
            if schedule and pd.notna(calendar_date)
            else None
        )
        frequency = extra.pop("frequency", None)
        threshold = {
            "daily": 10,
            "weekly": 21,
            "monthly": 150,
            "quarterly": 180,
            "annual": 900,
            "hourly": 2,
        }.get(frequency)
        if threshold is None:
            threshold = {
                "JODI Oil": 120,
                "EIA": 21,
                "CFTC": 14,
                "ICE": 14,
                "BakerHughes": 14,
            }.get(source)
        age = None if pd.isna(observation) else (as_of - observation).days
        freshness_age = extra.get("observation_age_hours", age)
        if frequency == "hourly" and freshness_age is not None:
            freshness_age /= 24
        # The publication calendar can be current while a coverage-gated global
        # aggregate still uses a much older observation. Keep both facts visible.
        observation_freshness = (
            "unknown"
            if freshness_age is None or threshold is None
            else "future"
            if freshness_age < 0
            else "stale"
            if freshness_age > threshold
            else "fresh"
        )
        rows.append(
            {
                "as_of_date": as_of_date,
                "source": source,
                "series": series,
                "observation_date": ""
                if pd.isna(observation)
                else observation.strftime("%Y-%m-%d"),
                "release_date": ""
                if pd.isna(release)
                else release.strftime("%Y-%m-%d"),
                "available_date": available_date,
                "downloaded_at": downloaded_at,
                "value": value,
                "unit": unit,
                "age_days": pd.NA
                if pd.isna(observation)
                else (as_of - observation).days,
                "observation_freshness": observation_freshness,
                "stale_after_days": threshold,
                "release_age_days": pd.NA
                if pd.isna(release)
                else (as_of - release).days,
                "availability_quality": availability_quality,
                "release_state": calendar["state"] if calendar else "",
                "next_release_expected_at": calendar["expected_at"] if calendar else "",
                "collector_failed_this_run": any(
                    step in failed_steps for step in steps
                ),
                "generated_at": generated_at,
                **extra,
            }
        )

    for name, cfg in load_json(CONFIG / "fred_series.json").items():
        if not (direct := cfg.get("publisher")):
            continue  # Retained histories are not current trading inputs.
        path = clean_path(DATA.parent, name, cfg)
        if not data_exists(path):
            continue
        frame = read_dataset_csv(path, low_memory=False)
        frame["_date"] = pd.to_datetime(frame["observation_date"], errors="coerce")
        frame["_value"] = pd.to_numeric(frame[cfg["series_id"]], errors="coerce")
        usable = frame.dropna(subset=["_date", "_value"]).sort_values("_date")
        if usable.empty:
            continue
        latest = usable.iloc[-1]
        downloaded_at = (
            _json_value(DATA.parent / US_MACRO_STATE, direct["release"]) or {}
        ).get("checked_at")
        first_seen = _first_seen(latest)
        add(
            publisher(cfg)[0],
            cfg["series_id"],
            latest["_date"],
            "",
            _available_date(first_seen),
            first_seen,
            latest["_value"],
            cfg.get("expected_unit", ""),
            "first_seen_by_collector" if first_seen else "first_seen_unknown",
            schedule="fred_daily" if cfg.get("frequency", "daily") == "daily" else None,
            steps=(US_MACRO_STEP,),
            last_checked_at=downloaded_at,
            frequency=cfg.get("frequency", "daily"),
        )

    def add_generation(cfg):
        try:
            with Catalog(DATA.parent).at() as view:
                latest = next(
                    (
                        point
                        for point in reversed(eia930.published_points(view))
                        if point["value"] is not None
                        and pd.Timestamp(point["date"]) <= as_of_timestamp
                    ),
                    None,
                )
                if latest is None:
                    return
                (available_at,) = view.db.execute(
                    "SELECT available_at FROM observation_revision_availability WHERE id=?",
                    [latest["revision_id"]],
                ).fetchone()
                publication = next(
                    (
                        run
                        for run in view.runs()
                        if run["source"] == "EIA" and run["dataset"] == eia930.DATASET
                    ),
                    {},
                )
        except NotPublished:
            return
        recorded_at = latest["recorded_at"]
        add(
            "EIA",
            cfg["series_id"],
            pd.Timestamp(latest["date"]).tz_localize(None),
            "",
            _available_date(available_at),
            "",  # catalog revision time is independent of the upstream download time
            latest["value"],
            "MWh",
            "recorded_by_catalog" if available_at else "first_seen_unknown",
            frequency="hourly",
            steps=("eia/generation.py",),
            observation_hour_ending_utc=latest["date"],
            observation_age_hours=(
                as_of_timestamp - pd.Timestamp(latest["date"])
            ).total_seconds()
            / 3600,
            catalog_recorded_at=recorded_at,
            catalog_available_at=available_at,
            catalog_generation=view.generation,
            catalog_published_at=view.published_at,
            catalog_revision_id=latest["revision_id"],
            catalog_input_sha256=latest["raw_sha256"],
            last_checked_at=publication.get("last_upstream_success_at"),
        )

    for name, cfg in load_json(CONFIG / "eia_series.json").items():
        if name == eia930.DATASET:
            add_generation(cfg)
            continue
        path = DATA / "clean" / "eia" / f"{name}.csv"
        if not data_exists(path):
            continue
        frame = read_dataset_csv(path, low_memory=False)
        frequency = cfg.get("frequency", "weekly")
        schedule = cfg.get(
            "release_schedule", "eia_wpsr" if frequency == "weekly" else None
        )
        frame["_date"] = pd.to_datetime(
            frame[cfg.get("observation_column", "period")], errors="coerce"
        )
        frame["_value"] = pd.to_numeric(frame["value"], errors="coerce")
        usable = frame.dropna(subset=["_date", "_value"]).sort_values("_date")
        if usable.empty:
            continue
        latest = usable.iloc[-1]
        downloaded_at = _json_value(
            DATA / "raw" / "eia" / f"{name}_latest.json", "fetched_at_utc"
        )
        first_seen = _first_seen(latest)
        revision_seen = _first_seen(latest, "revision_first_seen_at")
        add(
            "EIA",
            cfg["series_id"],
            latest["_date"],
            "",
            _available_date(revision_seen),
            first_seen,
            latest["_value"],
            cfg["expected_unit"],
            "first_seen_by_collector" if revision_seen else "first_seen_unknown",
            revision_first_seen_at=revision_seen,
            schedule=schedule,
            steps=(
                "eia/gas_weekly.py"
                if schedule == "eia_wngsr"
                else "eia/90_sync_all_eia.py",
            ),
            last_checked_at=downloaded_at,
            frequency=frequency,
        )

    # Canonical WTI/Brent spot (EIA RWTC/RBRTE via pricing/sync.py); replaces the frozen FRED copies.

    for name, (dataset, series_id, _) in CANONICAL_SPOT.items():
        path = spot_path(None, name, DATA)
        if not data_exists(path):
            continue
        frame = read_dataset_csv(path, low_memory=False)
        frame["_date"] = pd.to_datetime(frame["period"], errors="coerce")
        frame["_value"] = pd.to_numeric(frame["value"], errors="coerce")
        usable = frame.dropna(subset=["_date", "_value"]).sort_values("_date")
        if usable.empty:
            continue
        latest = usable.iloc[-1]
        first_seen = _first_seen(latest)
        revision_seen = _first_seen(latest, "revision_first_seen_at")
        add(
            "EIA",
            series_id,
            latest["_date"],
            "",
            _available_date(revision_seen),
            first_seen,
            latest["_value"],
            "USD/barrel",
            "first_seen_by_collector" if revision_seen else "first_seen_unknown",
            revision_first_seen_at=revision_seen,
            schedule="fred_daily",
            steps=("pricing/sync.py",),
            last_checked_at=_json_value(
                DATA / "raw" / "eia" / f"{dataset}_latest.json", "fetched_at_utc"
            ),
            frequency="daily",
        )

    cot_fields = {
        "open_interest": "contracts",
        "managed_money_net": "contracts",
        "managed_money_net_pct_oi": "%",
        "managed_money_net_wow_change": "contracts",
        "managed_money_net_z3y": "z-score",
        "producer_merchant_net": "contracts",
        "swap_dealer_net": "contracts",
    }
    for name, cfg in load_json(CONFIG / "cftc_markets.json").items():
        path = DATA / "clean" / "cftc" / f"{name}.csv"
        if not data_exists(path):
            continue
        frame = read_dataset_csv(path, low_memory=False).sort_values("observation_date")
        if frame.empty:
            continue
        latest = frame.iloc[-1]
        revision_seen = latest.get("revision_first_seen_at", "")
        revision_date = _available_date(revision_seen)
        for field, unit in cot_fields.items():
            if field not in frame.columns or pd.isna(latest[field]):
                continue
            add(
                cfg["source"],
                f"{name}.{field}",
                latest["observation_date"],
                latest.get("release_date", ""),
                revision_date,
                latest.get("downloaded_at", ""),
                latest[field],
                unit,
                "first_seen_normalized" if revision_date else "first_seen_unknown",
                revision_first_seen_at=revision_seen,
                schedule="cftc_cot" if cfg["source"] == "CFTC" else "ice_cot",
                steps=("cftc/40_sync_disaggregated.py", "cftc/41_cl_nymex.py")
                if cfg["source"] == "CFTC"
                else ("cftc/42_brent_ice.py",),
            )

    rig_path = DATA / "clean" / "rigs" / "us_rig_count_weekly.csv"
    if data_exists(rig_path):
        frame = read_dataset_csv(rig_path, low_memory=False).sort_values(
            "observation_date"
        )
        if not frame.empty:
            latest = frame.iloc[-1]
            for field in ("total_rigs", "oil_rigs", "gas_rigs", "misc_rigs"):
                add(
                    latest["source"],
                    field,
                    latest["observation_date"],
                    latest["release_date"],
                    latest["available_date"],
                    latest["downloaded_at"],
                    latest[field],
                    "rigs",
                    latest["availability_quality"],
                    schedule="baker_hughes",
                )

    jodi_files = [
        "crude_production_kbd",
        "crude_exports_kbd",
        "crude_imports_kbd",
        "crude_closing_stocks_kbbl",
        "crude_stock_change_kbbl",
        "crude_refinery_intake_kbd",
        "total_products_demand_kbd",
        "total_products_closing_stocks_kbbl",
    ]
    min_coverage_ratio, min_volume_coverage_ratio = thresholds(settings())

    for name in jodi_files:
        path = DATA / "clean" / "jodi" / f"{name}.csv"
        if not data_exists(path):
            continue
        usable = reported_rows(read_dataset_csv(path, low_memory=False))
        if usable.empty:
            continue
        # A global sum is only meaningful for a month most countries have reported.
        # Report the latest month passing the coverage gate, never a partial sum.
        panel = usable.pivot(
            index="TIME_PERIOD", columns="REF_AREA", values="OBS_VALUE"
        )
        coverage = coverage_gate(panel, min_coverage_ratio, min_volume_coverage_ratio)
        latest_reported = coverage.index.max()
        complete = coverage[coverage["complete"]]
        steps = (
            ("jodi/02_sync_secondary.py",)
            if name.startswith("total_products")
            else ("jodi/01_sync_primary.py",)
        )
        if complete.empty:
            add(
                "JODI Oil",
                f"global_{name}",
                "",
                "",
                "",
                "",
                pd.NA,
                "",
                "no_month_passes_coverage_gate",
                schedule=None,
                steps=steps,
                latest_reported_period=latest_reported,
                coverage_ratio=pd.NA,
                volume_coverage_ratio=pd.NA,
                reporting_countries=pd.NA,
                reference_countries=pd.NA,
                nonreporting_reference_value=pd.NA,
                nonreporting_countries="",
            )
            continue
        latest_period = complete.index.max()
        latest = usable[usable["TIME_PERIOD"].astype(str).eq(latest_period)]
        value = latest["OBS_VALUE"].sum(min_count=1)
        units = sorted(latest["UNIT_MEASURE"].dropna().astype(str).unique())
        observation_date = pd.Period(latest_period, freq="M").end_time.normalize()
        manifest_name = "secondary" if name.startswith("total_products") else "primary"
        manifest_path = DATA.parent / "state" / f"jodi_{manifest_name}_manifest.json"
        downloaded_at = ""
        if manifest_path.exists():
            manifest = load_json(manifest_path)
            downloaded_at = (
                manifest.get("files", {})
                .get(str(observation_date.year), {})
                .get("checked_at_utc", "")
            )
        add(
            "JODI Oil",
            f"global_{name}",
            observation_date,
            "",
            _available_date(downloaded_at),
            downloaded_at,
            value,
            "/".join(units),
            "latest_source_check",
            # The release calendar follows the newest reported month, not the gated one.
            schedule="jodi_monthly",
            steps=steps,
            release_reference_period=latest_reported,
            latest_reported_period=latest_reported,
            coverage_ratio=round(float(complete.loc[latest_period, "count_ratio"]), 4),
            volume_coverage_ratio=round(
                float(complete.loc[latest_period, "volume_ratio"]), 4
            ),
            reporting_countries=int(complete.loc[latest_period, "reporting"]),
            reference_countries=int(complete.loc[latest_period, "reference"]),
            # The sum excludes countries silent for over 12 months (typical volume, same unit).
            nonreporting_reference_value=round(
                float(complete.loc[latest_period, "nonreporting_volume"]), 1
            ),
            nonreporting_countries=complete.loc[
                latest_period, "nonreporting_countries"
            ],
        )

    out = pd.DataFrame(rows)
    if out.empty:
        return "No source data is available for the current snapshot."
    out = out.sort_values(["source", "series"]).reset_index(drop=True)
    path = DATA / "asof" / "oil_current_snapshot.csv"
    atomic_write_csv(out, path)
    print(out.to_string(index=False))
    print(f"\nSaved: {path}")


if __name__ == "__main__":
    if error := main():
        raise SystemExit(error)
