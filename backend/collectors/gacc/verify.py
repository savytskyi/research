"""Audit stored GACC monthly quantities and derived rates without live requests."""

import calendar
import json
import pandas as pd
from backend.collectors.gacc.analytics import BARRELS_PER_TONNE, month_offset
from backend.storage.path_io import read_dataset_csv
from backend.common.common import DATA, ROOT, atomic_write_json
from backend.storage.path_io import atomic_write_csv


def verify(data_dir=DATA, report_dir=ROOT / "reports"):
    directory = data_dir / "clean" / "gacc"
    raw = read_dataset_csv(directory / "china_petroleum_trade_monthly.csv")
    derived = read_dataset_csv(directory / "derived_monthly.csv")
    metrics = json.loads((directory / "metrics.json").read_text())
    assert not raw.duplicated(["series", "period"]).any()
    assert raw.units.eq("metric_tonnes").all()
    assert raw.value.ge(0).all()
    assert not derived.duplicated(["series", "period"]).any()
    for row in raw.to_dict("records"):
        factor = {"10000T": 10000, "T": 1}[row["original_unit"]]
        if row["derivation"] == "reported_monthly":
            expected = row["original_value"] * factor
        elif row["derivation"] == "january_ytd":
            assert row["period"][5:7] == "01"
            expected = row["original_ytd_value"] * factor
        else:
            assert row["derivation"] == "ytd_difference"
            expected = row["original_ytd_value"] * factor - row["previous_ytd_tonnes"]
            assert row["previous_ytd_source_url"]
            if pd.notna(row["available_date"]) and pd.notna(
                row["previous_ytd_published_at"]
            ):
                assert row["available_date"] >= row["previous_ytd_published_at"]
        assert abs(row["value"] - expected) < 1e-8
    raw_index = raw.set_index(["series", "period"])
    for row in derived[derived.derivation.eq("exports_minus_imports")].to_dict(
        "records"
    ):
        prefix = "CHINA_" + row["product"]
        exports = raw_index.loc[(prefix + "_EXPORTS", row["period"])]
        imports = raw_index.loc[(prefix + "_IMPORTS", row["period"])]
        assert abs(row["value"] - (exports.value - imports.value)) < 1e-8
        if pd.notna(exports.available_date) and pd.notna(imports.available_date):
            assert row["available_date"] == max(
                exports.available_date, imports.available_date
            )

    comparisons = []
    for series in [
        "CHINA_CRUDE_OIL_IMPORTS",
        "CHINA_DIESEL_EXPORTS",
        "CHINA_GASOLINE_EXPORTS",
        "CHINA_JET_FUEL_EXPORTS",
    ]:
        rows = raw[raw.series.eq(series)].sort_values("period")
        assert len(rows) >= 12, f"{series}: fewer than 12 observations"
        dates = rows.set_index("period").value.to_dict()
        rates = (
            derived[derived.series.eq(series + "_KBD")]
            .set_index("period")
            .value.to_dict()
        )
        for row in rows.tail(12).to_dict("records"):
            period, value = row["period"], row["value"]
            days = calendar.monthrange(int(period[:4]), int(period[5:7]))[1]
            expected = value * BARRELS_PER_TONNE[row["product"]] / days / 1000
            assert abs(rates[period] - expected) < 1e-8

            def change(n):
                previous = dates.get(month_offset(period, -n))
                return (value / previous - 1) * 100 if previous else None

            comparisons.append(
                dict(
                    series=series,
                    period=period,
                    tonnes=value,
                    mt=value / 1e6,
                    kbd=rates[period],
                    mom_pct=change(1),
                    yoy_pct=change(12),
                    source_url=row["source_url"],
                )
            )
        last = comparisons[-1]
        for name in ("mom_pct", "yoy_pct"):
            expected, actual = last[name], metrics[series][name]
            assert (expected is None and actual is None) or abs(
                expected - actual
            ) < 1e-8
    coverage = raw.groupby("series").period.agg(["min", "max", "count"]).reset_index()
    atomic_write_csv(
        pd.DataFrame(comparisons), report_dir / "gacc_latest_12_months.csv"
    )
    atomic_write_csv(coverage, report_dir / "gacc_coverage.csv")
    for series, period, expected in [
        ("CHINA_DIESEL_EXPORTS", "2023-01-01", 2390000),
        ("CHINA_GASOLINE_EXPORTS", "2023-01-01", 1240000),
        ("CHINA_JET_FUEL_EXPORTS", "2023-01-01", 1440000),
        ("CHINA_CRUDE_OIL_IMPORTS", "2025-10-01", 48360000),
    ]:
        match = raw[raw.series.eq(series) & raw.period.eq(period)]
        assert len(match) == 1 and match.iloc[0].value == expected
    result = dict(
        status="passed",
        canonical_observations=len(raw),
        series=len(coverage),
        raw_quantities_reconciled=len(raw),
        net_flows_reconciled=int(derived.derivation.eq("exports_minus_imports").sum()),
        duplicate_keys=0,
        latest_months_checked=len(comparisons),
        external_spot_checks=4,
        derivation_counts=raw.derivation.value_counts().to_dict(),
        latest=[
            r
            for r in comparisons
            if r["period"] == max(p["period"] for p in comparisons)
        ],
    )
    atomic_write_json(result, report_dir / "gacc_verification.json")
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    verify()
