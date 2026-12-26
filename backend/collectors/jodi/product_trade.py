"""Refined-product imports and exports (KBD) for every JODI secondary product group.

One pass over secondary_all.csv instead of one extract() per product/flow pair.
TOTPRODS is JODI's own total: LPG + NAPHTHA + GASOLINE + KEROSENE + GASDIES +
RESFUEL + ONONSPEC. JETKERO is an "of which" line inside KEROSENE, so the groups
must never be summed into a total. Non-numeric observations ("-", blank) stay empty.
"""

import pandas as pd
from backend.storage.path_io import data_exists, read_dataset_csv
from backend.common.common import DATA, print_summary
from backend.storage.path_io import atomic_write_csv
from backend.storage.system import append_run_log
from backend.common.common import merge_revisions
from backend.storage.path_io import read_csv_if_exists

NAME = "product_trade_kbd"
PRODUCTS = [
    "TOTPRODS",
    "LPG",
    "NAPHTHA",
    "GASOLINE",
    "KEROSENE",
    "JETKERO",
    "GASDIES",
    "RESFUEL",
    "ONONSPEC",
]
FLOWS = ["TOTIMPSB", "TOTEXPSB"]
UNIT = "KBD"


def select(df):
    mask = (
        df["ENERGY_PRODUCT"].astype(str).isin(PRODUCTS)
        & df["FLOW_BREAKDOWN"].astype(str).isin(FLOWS)
        & (df["UNIT_MEASURE"].astype(str) == UNIT)
    )
    out = df.loc[mask].copy()
    found = set(zip(out["ENERGY_PRODUCT"], out["FLOW_BREAKDOWN"]))
    missing = sorted({(p, f) for p in PRODUCTS for f in FLOWS} - found)
    if missing:
        raise SystemExit(
            f"JODI secondary file lacks product/flow pairs in {UNIT}: {missing}"
        )
    out["OBS_VALUE"] = pd.to_numeric(out["OBS_VALUE"], errors="coerce")
    return out.sort_values(
        ["TIME_PERIOD", "REF_AREA", "ENERGY_PRODUCT", "FLOW_BREAKDOWN"]
    )


def main():
    src = DATA / "clean" / "jodi" / "secondary_all.csv"
    if not data_exists(src):
        raise SystemExit(f"Missing {src}. Run JODI sync first.")
    out = select(read_dataset_csv(src, low_memory=False))
    path = DATA / "clean" / "jodi" / f"{NAME}.csv"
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
        NAME,
        "ok",
        len(old),
        len(out),
        added,
        revised,
        f"{'+'.join(PRODUCTS)} / {'+'.join(FLOWS)} / {UNIT}",
    )
    print_summary(NAME, out, added, revised, "TIME_PERIOD")


if __name__ == "__main__":
    main()
