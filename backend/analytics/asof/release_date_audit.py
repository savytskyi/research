"""Generate the source-by-source point-in-time safety audit."""

import pandas as pd

from backend.common.common import CONFIG, ROOT, load_json  # noqa: E402
from backend.storage.path_io import atomic_write_csv  # noqa: E402


def main():
    availability = load_json(CONFIG / "source_availability.json")
    rows = []

    def add(source, series, frequency, observation, availability_key, notes=""):
        policy = availability[availability_key]
        rows.append(
            {
                "source": source,
                "series": series,
                "observation_frequency": frequency,
                "observation_date_available": observation,
                "historical_release_date_available": (
                    "yes" if policy["historical_release_date_available"] else "no"
                ),
                "typical_release_lag": policy["typical_release_lag"],
                "safe_for_historical_asof_model": policy[
                    "safe_for_historical_asof_model"
                ],
                "notes": f"{policy['notes']} {notes}".strip(),
            }
        )

    jodi_series = [
        "crude_production_kbd (CRUDEOIL/INDPROD/KBD)",
        "crude_exports_kbd (CRUDEOIL/TOTEXPSB/KBD)",
        "crude_imports_kbd (CRUDEOIL/TOTIMPSB/KBD)",
        "crude_closing_stocks_kbbl (CRUDEOIL/CLOSTLV/KBBL)",
        "crude_stock_change_kbbl (CRUDEOIL/STOCKCH/KBBL)",
        "crude_stock_change_kbd (derived from monthly KBBL)",
        "crude_refinery_intake_kbd (CRUDEOIL/REFINOBS/KBD)",
        "total_products_demand_kbd (TOTPRODS/TOTDEMO/KBD)",
        "total_products_closing_stocks_kbbl (TOTPRODS/CLOSTLV/KBBL)",
    ]
    for series in jodi_series:
        add(
            "JODI Oil",
            series,
            "monthly",
            "yes - YYYY-MM reference period; normalize to month-end for age calculations",
            "jodi_monthly",
            "Mutable annual files have no per-observation first-release or revision date.",
        )

    # The EIA catalog includes datasets with distinct publication clocks.
    eia_policies = {
        "eia_weekly": (
            "EIA Weekly Petroleum Status Report",
            "weekly ending Friday",
            "yes - API period is the week-ending date",
            "Official archive: https://www.eia.gov/petroleum/supply/weekly/archive/",
        ),
        "eia_wngsr": (
            "EIA Weekly Natural Gas Storage Report",
            "weekly ending Friday",
            "yes - API period is the week-ending date",
            "Official source: https://www.eia.gov/naturalgas/storage/",
        ),
        "eia_930": (
            "EIA Hourly Electric Grid Monitor",
            "hourly",
            "yes - hour ending in UTC",
            "Official source: https://www.eia.gov/electricity/930-content/about.html",
        ),
    }
    for cfg in load_json(CONFIG / "eia_series.json").values():
        policy = cfg.get("release_schedule", "eia_weekly")
        source, frequency, observation, notes = eia_policies[policy]
        add(
            source,
            f"{cfg['series_id']} - {cfg['description']}",
            frequency,
            observation,
            policy,
            notes,
        )

    for cfg in load_json(CONFIG / "fred_series.json").values():
        add(
            "Macro series",
            f"{cfg['series_id']} - {cfg['description']}",
            cfg.get("frequency", "daily"),
            "yes - exact observation date",
            "fred_daily"
            if cfg.get("frequency", "daily") == "daily"
            else "fred_monthly",
            "Use verified publisher editions at each historical cutoff. See reports/publisher_vintages.json.",
        )

    for name, cfg in load_json(CONFIG / "cftc_markets.json").items():
        key = "cftc_weekly" if cfg["source"] == "CFTC" else "ice_cot_weekly"
        add(
            f"{cfg['source']} Commitments of Traders",
            f"{name} - {cfg['description']}",
            "Monday and Wednesday positions from 2026-12-14"
            if cfg["source"] == "CFTC"
            else "weekly Tuesday positions",
            "yes - report/position date",
            key,
            "estimated_release_date is metadata only and is never used as historical availability.",
        )

    add(
        "Baker Hughes via AOGR",
        "us_rig_count_weekly - total/oil/gas/misc rigs",
        "weekly Friday",
        "yes - source report date",
        "baker_hughes_weekly",
    )

    for product in ("gasoline", "diesel", "combined"):
        add(
            "Mysteel / Longzhong (隆众资讯)",
            f"CHINA_{product.upper()}_COMMERCIAL_INVENTORY",
            "weekly",
            "yes - explicit survey/reference date from article or title",
            "mysteel_weekly",
            "Combined inventory is the sum of same-date gasoline and diesel absolute tonnes."
            if product == "combined"
            else "Absolute inventory in metric tonnes; public numerical article text.",
        )

    out = pd.DataFrame(
        rows,
        columns=[
            "source",
            "series",
            "observation_frequency",
            "observation_date_available",
            "historical_release_date_available",
            "typical_release_lag",
            "safe_for_historical_asof_model",
            "notes",
        ],
    )
    path = ROOT / "reports" / "release_date_audit.csv"
    atomic_write_csv(out, path)
    print(out.to_string(index=False))
    print(f"\nSaved: {path}")


if __name__ == "__main__":
    raise SystemExit(main())
