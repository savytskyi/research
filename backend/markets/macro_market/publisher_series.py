"""Reviewed publisher bindings for the shared macro SDMX collector."""

import json

from backend.common.paths import CHECKOUT

BINDINGS = json.loads((CHECKOUT / "config/macro_publisher_series.json").read_text())
BIS_FLOW = "BIS,WS_EER,1.0"
ECB_KEY = "FM.D.U2.EUR.4F.KR.DFR.LEV"
OECD = "https://sdmx.oecd.org/public/rest/data/"
IMF = "https://api.imf.org/external/sdmx/3.0/data/dataflow/"
OECD_FLOWS = {
    "oecd_bond_yields": (
        "OECD.SDD.STES,DSD_STES@DF_FINMARK,4.0",
        "REF_AREA FREQ MEASURE UNIT_MEASURE ACTIVITY ADJUSTMENT TRANSFORMATION TIME_HORIZ METHODOLOGY",
    ),
    "oecd_unemployment": (
        "OECD.SDD.TPS,DSD_LFS@DF_IALFS_UNE_M,1.0",
        "REF_AREA MEASURE UNIT_MEASURE TRANSFORMATION ADJUSTMENT SEX AGE ACTIVITY FREQ",
    ),
    "oecd_leading_indicators": (
        "OECD.SDD.STES,DSD_STES@DF_CLI,4.1",
        "REF_AREA FREQ MEASURE UNIT_MEASURE ACTIVITY ADJUSTMENT TRANSFORMATION TIME_HORIZ METHODOLOGY",
    ),
}
IMF_FLOWS = {
    "imf_real_gdp": (
        "IMF.STA/QNEA/7.0.0",
        "COUNTRY INDICATOR PRICE_TYPE S_ADJUSTMENT TYPE_OF_TRANSFORMATION FREQUENCY",
        "https://data.imf.org/Datasets/QNEA",
    ),
    "imf_commodity_prices": (
        "IMF.RES/PCPS/9.0.0",
        "COUNTRY INDICATOR DATA_TRANSFORMATION FREQUENCY",
        "https://data.imf.org/en/datasets/IMF.RES%3APCPS",
    ),
}


def combined_key(dataset, dimension):
    keys = [key.split(".") for key in BINDINGS[dataset]]
    parts = keys[0].copy()
    parts[dimension] = "+".join(key[dimension] for key in keys)
    return ".".join(parts)


DATASETS = {
    "real_effective_exchange_rates": (
        "BIS",
        f"https://stats.bis.org/api/v1/data/{BIS_FLOW}/"
        + combined_key("real_effective_exchange_rates", 3),
        "monthly",
    ),
    "ecb_deposit_rate": (
        "ECB",
        "https://data-api.ecb.europa.eu/service/data/FM/" + ECB_KEY.removeprefix("FM."),
        "daily",
    ),
    **{
        dataset: ("OECD", f"{OECD}{flow}/{combined_key(dataset, 0)}", "monthly")
        for dataset, (flow, _) in OECD_FLOWS.items()
    },
    **{
        dataset: (
            "IMF",
            f"{IMF}{flow}/{combined_key(dataset, 0 if dataset == 'imf_real_gdp' else 1)}",
            "quarterly" if dataset == "imf_real_gdp" else "monthly",
        )
        for dataset, (flow, _, _) in IMF_FLOWS.items()
    },
}

FULL_SNAPSHOTS = BINDINGS.keys()


def definition(dataset, row):
    scale = 1
    basis = None
    if dataset == "real_effective_exchange_rates":
        key = ".".join(
            row[column] for column in ("FREQ", "EER_TYPE", "EER_BASKET", "REF_AREA")
        )
        native_unit = row["UNIT_MEASURE"]
        if native_unit != "882":
            raise ValueError(f"Unexpected BIS EER index basis: {native_unit}")
        basis = "2020=100"
        url = f"https://data.bis.org/topics/EER/{BIS_FLOW}/{key}"
    elif dataset == "ecb_deposit_rate":
        key = row["KEY"]
        native_unit = row["UNIT"]
        if (row["FREQ"], native_unit, row["UNIT_MULT"]) != ("D", "PCPA", "0"):
            raise ValueError("Unexpected ECB deposit rate frequency or unit")
        url = f"https://data.ecb.europa.eu/data/datasets/FM/{key}"
    elif dataset in OECD_FLOWS:
        flow, dimensions = OECD_FLOWS[dataset]
        agency, name, version = flow.split(",")
        key = ".".join(row[column] for column in dimensions.split())
        native_unit = row["UNIT_MEASURE"]
        if (
            row["DATAFLOW"] != f"{agency}:{name}({version})"
            or row["UNIT_MULT"] != "0"
            or row["BASE_PER"]
        ):
            raise ValueError(
                f"Unexpected OECD flow, unit multiplier or base period: {key}"
            )
        url = f"https://data-explorer.oecd.org/vis?df[ag]={agency}&df[id]={name}&df[vs]={version}&dq={key}"
    else:
        flow, dimensions, url = IMF_FLOWS[dataset]
        agency, name, version = flow.split("/")
        key = ".".join(row[column] for column in dimensions.split())
        if row["STRUCTURE_ID"] != f"{agency}:{name}({version})" or row["SCALE"] != "0":
            raise ValueError(f"Unexpected IMF flow or scale: {key}")
        if dataset == "imf_real_gdp":
            if row["IFS_FLAG"] != "true":
                return None
            basis = row["REFERENCE_PERIOD_REPORTED"]
            if basis != BINDINGS[dataset][key]["reference_period"]:
                raise ValueError(f"Unexpected IMF GDP reference period: {key} {basis}")
            native_unit, scale = "local currency units", 1_000_000
        else:
            native_unit = "USD/tonne"
    if key not in BINDINGS[dataset]:
        raise ValueError(f"Unexpected publisher series key: {dataset} {key}")
    spec = BINDINGS[dataset][key]
    code = spec["fred_id"]
    provider = DATASETS[dataset][0]
    meta = {
        "code": code,
        "title": spec["title"],
        "country": spec.get("country"),
        "region": spec.get(
            "region", "Global" if dataset == "imf_commodity_prices" else None
        ),
        "metric": spec["metric"],
        "unit": spec["unit"],
        "native_key": key,
        "native_unit": native_unit,
        "source_organization": provider,
        "source_url": url,
        "legacy_fred_id": code,
    }
    if basis:
        meta["reference_period"] = basis
    if note := spec.get("edition_note"):
        meta["definition"] = note
    if scale != 1:
        meta["conversion"] = "Source levels divided by one million"
    return key, meta, scale
