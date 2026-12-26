import pandas as pd
from backend.storage.path_io import data_exists, read_dataset_csv
from backend.common.common import DATA, print_summary
from backend.storage.path_io import atomic_write_csv
from backend.storage.system import append_run_log
from backend.common.common import merge_revisions
from backend.storage.path_io import read_csv_if_exists


def extract(name, kind, product, flow, unit=None):
    src = DATA / "clean" / "jodi" / f"{kind}_all.csv"
    if not data_exists(src):
        raise SystemExit(f"Missing {src}. Run JODI sync first.")
    df = read_dataset_csv(src, low_memory=False)

    mask = (df["ENERGY_PRODUCT"].astype(str) == product) & (
        df["FLOW_BREAKDOWN"].astype(str) == flow
    )
    if unit:
        mask &= df["UNIT_MEASURE"].astype(str) == unit

    out = df.loc[mask].copy()
    if out.empty:
        avail = df[
            ["ENERGY_PRODUCT", "FLOW_BREAKDOWN", "UNIT_MEASURE"]
        ].drop_duplicates()
        print(avail.sort_values(list(avail.columns)).to_string(index=False))
        raise SystemExit(
            f"No JODI rows matched product={product}, flow={flow}, unit={unit}"
        )

    out["OBS_VALUE"] = pd.to_numeric(out["OBS_VALUE"], errors="coerce")
    out = out.sort_values(["TIME_PERIOD", "REF_AREA"])
    path = DATA / "clean" / "jodi" / f"{name}.csv"
    old = read_csv_if_exists(path)
    key = [
        "REF_AREA",
        "TIME_PERIOD",
        "ENERGY_PRODUCT",
        "FLOW_BREAKDOWN",
        "UNIT_MEASURE",
    ]
    _, added, revised = merge_revisions(old, out, key)
    atomic_write_csv(out, path)
    append_run_log(
        "JODI-extract",
        name,
        "ok",
        len(old),
        len(out),
        added,
        revised,
        f"{product}/{flow}/{unit or 'all units'}",
    )
    print_summary(name, out, added, revised, "TIME_PERIOD")
    return out


def monthly_kbbl_to_kbd(source_name, output_name):
    """Convert a monthly KBBL flow to its average KBD rate for that month."""
    src = DATA / "clean" / "jodi" / f"{source_name}.csv"
    if not data_exists(src):
        raise SystemExit(f"Missing {src}. Run its extractor first.")

    out = read_dataset_csv(src, low_memory=False)
    dates = pd.to_datetime(out["TIME_PERIOD"].astype(str) + "-01", errors="coerce")
    if dates.isna().any():
        raise RuntimeError(
            f"Cannot convert {source_name}: {int(dates.isna().sum())} invalid months"
        )

    source_values = pd.to_numeric(out["OBS_VALUE"], errors="coerce")
    out["SOURCE_OBS_VALUE_KBBL"] = source_values
    out["OBS_VALUE"] = source_values / dates.dt.days_in_month
    out["UNIT_MEASURE"] = "KBD"
    out = out.sort_values(["TIME_PERIOD", "REF_AREA"])

    path = DATA / "clean" / "jodi" / f"{output_name}.csv"
    old = read_csv_if_exists(path)
    key = [
        "REF_AREA",
        "TIME_PERIOD",
        "ENERGY_PRODUCT",
        "FLOW_BREAKDOWN",
        "UNIT_MEASURE",
    ]
    _, added, revised = merge_revisions(old, out, key)
    atomic_write_csv(out, path)
    append_run_log(
        "JODI-derived",
        output_name,
        "ok",
        len(old),
        len(out),
        added,
        revised,
        f"{source_name}: KBBL divided by calendar days in month",
    )
    print_summary(output_name, out, added, revised, "TIME_PERIOD")
    return out


def country_view(source_name, output_name, countries):
    src = DATA / "clean" / "jodi" / f"{source_name}.csv"
    if not data_exists(src):
        raise SystemExit(f"Missing {src}. Run its extractor first.")
    df = read_dataset_csv(src, low_memory=False)
    out = df[df["REF_AREA"].isin(countries)].copy()
    out = out.sort_values(["TIME_PERIOD", "REF_AREA"])
    path = DATA / "clean" / "jodi" / f"{output_name}.csv"
    atomic_write_csv(out, path)
    print_summary(output_name, out, date_col="TIME_PERIOD")
