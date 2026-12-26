"""Expose reported product closing stocks already in the public JODI downloads.

No extra upstream requests, density assumptions, or synthetic product totals.
"""

import csv
import io

from backend.storage.path_io import read_dataset_csv

PRODUCTS = {
    "NGL": ("ngl", "Natural gas liquids"),
    "OTHERCRUDE": (
        "other_primary_oil",
        "Other primary oil (refinery feedstocks + additives/oxygenates + other hydrocarbons)",
    ),
    "TOTCRUDE": ("crude_ngl_other", "Crude oil + NGL + other primary oil"),
    "GASOLINE": ("gasoline", "Motor and aviation gasoline"),
    "GASDIES": ("diesel_gasoil", "Gas/diesel oil"),
    "RESFUEL": ("fuel_oil", "Residual fuel oil"),
    "JETKERO": ("jet_kerosene", "Kerosene-type jet fuel"),
    "KEROSENE": ("total_kerosene", "Total kerosene (including kerosene-type jet fuel)"),
    "LPG": ("lpg", "Liquefied petroleum gases"),
    "NAPHTHA": ("naphtha", "Naphtha"),
    "ONONSPEC": ("other_products", "Other petroleum products"),
}
PRIMARY = {"NGL", "OTHERCRUDE", "TOTCRUDE"}
NAME = "inventory_products"


def load(content):
    from backend.markets.energy.models import Series
    from backend.markets.energy.models import observation
    from backend.markets.energy.time import period

    grouped = {}
    seen = {}
    for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
        code = row["ENERGY_PRODUCT"]
        if (
            code not in PRODUCTS
            or row["FLOW_BREAKDOWN"] != "CLOSTLV"
            or row["UNIT_MEASURE"] != "KBBL"
        ):
            raise ValueError("Unexpected JODI inventory definition or unit")
        normalized_period = period(row["TIME_PERIOD"], "monthly")
        key = (row["REF_AREA"], code, normalized_period)
        if key in seen and seen[key] != row:
            raise ValueError("Conflicting JODI inventory observations")
        seen[key] = row
        grouped.setdefault((row["REF_AREA"], code), []).append(row)
    for (country, code), rows in sorted(grouped.items()):
        product, label = PRODUCTS[code]
        definition = Series(
            "JODI",
            f"{code}/CLOSTLV/KBBL",
            country,
            "oil",
            product,
            "stocks",
            "monthly",
            "kb",
            label + " closing stocks",
            stale_after_days=120,
            scope="jodi:reported_closing_stocks:" + code,
            metadata={
                "source_url": "https://www.jodidata.org/oil/database/data-downloads.aspx",
                "definition": label
                + "; country-reported end-month closing stocks. Ownership is not split; not commercial-only stocks.",
                "native_product": code,
                "native_flow": "CLOSTLV",
                "licence": "Public free statistical downloads; JODI retains intellectual-property rights; no blanket open licence or express automation grant identified.",
                "licence_url": "https://www.jodidata.org/terms-of-use.aspx",
                "attribution": "Source: JODI Oil / nationally sanctioned submissions; processed by oil-data-collectors.",
                "coverage_note": "Reporting countries and periods vary. Overlapping product totals remain separate. Retrieval is not original publication time.",
            },
        )
        yield (
            definition,
            [
                observation(r, "TIME_PERIOD", "OBS_VALUE", "KBBL", "kb", "JODI")
                for r in rows
            ],
        )


def extract(root):
    import pandas as pd
    from backend.storage.path_io import atomic_write_csv
    from backend.storage.system import append_run_log

    parts = []
    for kind, codes in [("primary", PRIMARY), ("secondary", set(PRODUCTS) - PRIMARY)]:
        path = root / "data/clean/jodi" / f"{kind}_all.csv"
        for frame in read_dataset_csv(
            path, chunksize=250000, dtype=str, keep_default_na=False
        ):
            selected = frame.loc[
                frame.ENERGY_PRODUCT.isin(codes)
                & (frame.FLOW_BREAKDOWN == "CLOSTLV")
                & (frame.UNIT_MEASURE == "KBBL")
            ].copy()
            if not selected.empty:
                selected["SOURCE_OBS_VALUE"] = selected.OBS_VALUE
                parsed = pd.to_numeric(selected.OBS_VALUE, errors="coerce")
                missing = selected.OBS_VALUE.isna() | selected.OBS_VALUE.isin(
                    ["-", "x", "X", "..", ".", "NA", ""]
                )
                if (parsed.isna() & ~missing).any():
                    raise ValueError(
                        "Unrecognized JODI stock value; previous snapshot retained"
                    )
                selected["OBS_VALUE"] = parsed
                parts.append(selected)
    if not parts:
        raise ValueError("No product stocks; previous snapshot retained")
    data = pd.concat(parts, ignore_index=True).sort_values(
        ["REF_AREA", "ENERGY_PRODUCT", "TIME_PERIOD"]
    )
    missing_products = set(PRODUCTS) - set(data.ENERGY_PRODUCT)
    if missing_products:
        raise ValueError(
            "Incomplete JODI inventory snapshot; missing product categories: "
            + ", ".join(sorted(missing_products))
        )
    # Validate the whole replacement before committing any derived file.
    list(load(data.to_csv(index=False).encode()))
    path = root / "data/clean/jodi" / f"{NAME}.csv"
    atomic_write_csv(data, path)
    append_run_log(
        "JODI-extract",
        NAME,
        "ok",
        0,
        len(data),
        0,
        0,
        "Extracted native CLOSTLV/KBBL from existing public primary and secondary snapshots; no new upstream fetch",
    )
    print(
        f"JODI product inventories: {len(data)} rows, {data.REF_AREA.nunique()} country/economy codes"
    )


if __name__ == "__main__":
    from backend.common.common import ROOT

    extract(ROOT)
