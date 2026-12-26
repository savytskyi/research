"""Decode JSON-stat by named dimensions; preserve native definitions and flags."""

import calendar
import gzip
import json
from backend.collectors.eurostat.jsonstat import (
    API as API,
    categories as categories,
    cells,
    geo_country,
)
from backend.markets.energy.models import Series, Observation

DATASETS = (
    "nrg_cb_oilm",
    "nrg_stk_oilm",
    "nrg_cb_cosm",
    "nrg_stk_oem",
    "nrg_ti_oilm",
    "nrg_te_oilm",
    "avia_paoc",
)
# Partner breakdowns of nrg_ti_oilm/nrg_te_oilm for individual reporters (members, EFTA,
# candidates). Opt-in: collected only when requested by name. The EU27 aggregate reporter is
# never collected here; its extra-EU partner flows come from Comext (petroleum_trade).
PARTNER_DATASETS = {
    "nrg_ti_oilm_partner": "nrg_ti_oilm",
    "nrg_te_oilm_partner": "nrg_te_oilm",
}
# Headline products only; finer SIEC detail and *XR* bio-exclusion variants stay in the totals.
PARTNER_PRODUCTS = (
    "O4000",
    "O4100_TOT",
    "O4200",
    "O4600",
    "O4630",
    "O4640",
    "O4652",
    "O4661",
    "O4671",
    "O4680",
)
# Partner codes that are sums of other partner codes. Never stored as partner series, so
# summing partner series cannot double-count (TOTAL itself comes from the totals snapshot).
# Published values are whole kilotonnes; a partner breakdown within this of TOTAL reproduces it.
BREAKDOWN_TOLERANCE_KT = 0.5
PARTNER_AGGREGATES = {"TOTAL", "EU27_2020", "EU28", "AME_LAT", "ASI_NME"}
# Coding changes over time; verified never to overlap with CN/TW in the same month.
PARTNER_ALIASES = {"CN_X_HK": "CN", "TW_CAP": "TW"}
PRODUCTS = {
    "O4000": "total_oil",
    "O4100_TOT_4200-4500": "crude_and_feedstocks",
    "O4100_TOT": "crude",
    "O4200": "ngl",
    "O4300": "refinery_feedstocks",
    "O4400": "additives_oxygenates",
    "O4410": "biofuels_blending",
    "O4500": "other_hydrocarbons",
    "O4600": "total_petroleum_products",
    "O4610": "refinery_gas",
    "O4620": "ethane",
    "O4630": "lpg",
    "O4640": "naphtha",
    "O4651": "aviation_gasoline",
    "O4652": "gasoline",
    "O4652XR5210B": "gasoline",
    "O4653": "gasoline_jet_fuel",
    "O4661": "jet_kerosene",
    "O4661XR5230B": "jet_kerosene",
    "O4669": "other_kerosene",
    "O4671": "diesel_gasoil",
    "O4671XR5220B": "diesel_gasoil",
    "O46711": "road_diesel",
    "O46712": "heating_gasoil",
    "O4680": "fuel_oil",
    "O4681": "low_sulphur_fuel_oil",
    "O46811": "very_low_sulphur_fuel_oil",
    "O4682": "high_sulphur_fuel_oil",
    "O4690XO4694": "other_products",
    "O4694": "petroleum_coke",
    "R5210B": "blended_biogasoline",
    "R5220B": "blended_biodiesel",
    "R5230": "bio_jet_kerosene",
    "R5230B": "blended_bio_jet_kerosene",
}
BALANCES = {
    "IPRD": "production",
    "IMP": "imports",
    "EXP": "exports",
    "RI_OBS": "throughput",
    "GID_OBS": "consumption",
    "ND_TP": "consumption",
    "TO_RPI_RO": "production",
    "STK_CHG": "stock_change",
}


def upstream(dataset):
    return PARTNER_DATASETS.get(dataset, dataset)


def partner_kind(code):
    """('aggregate'|'country'|'residual', iso2 or None). Residuals (other/not specified,
    historical or unmapped territories) complete the total but have no country."""
    if code in PARTNER_AGGREGATES:
        return "aggregate", None
    try:
        return "country", geo_country(PARTNER_ALIASES.get(code, code))
    except (KeyError, ValueError):
        return "residual", None


def snapshot_name(path):
    """State key of a clean snapshot: partner snapshots are gzip-compressed (.json.gz)."""
    return path.name.removesuffix(".gz").removesuffix(".json")


def snapshot_paths(root):
    base = root / "data/clean/eurostat"
    return sorted([*base.glob("*.json"), *base.glob("*.json.gz")])


def load(content):
    if content[:2] == b"\x1f\x8b":
        content = gzip.decompress(content)
    envelope = json.loads(content)
    dataset, payload = envelope["dataset"], envelope["payload"]
    if dataset in PARTNER_DATASETS:
        yield from load_partners(envelope)
        return
    from backend.collectors.eurostat.macro import MACRO, load as macro_load

    if dataset in MACRO:
        yield from macro_load(envelope)
        return
    if dataset not in DATASETS:
        raise ValueError("Unregistered Eurostat dataset")
    if dataset == "avia_paoc":
        from backend.collectors.aviation.eurostat import load as aviation_load

        yield from aviation_load(envelope)
        return
    grouped = {}
    labels = {
        d: payload["dimension"][d]["category"].get("label", {}) for d in payload["id"]
    }
    for native, value, flag in cells(payload):
        if native["freq"] != "M":
            continue
        geo = native["geo"]
        if "partner" in native and native["partner"] != "TOTAL":
            continue
        if geo != envelope["geo"]:
            raise ValueError("Country mismatch")
        code = native.get("siec", "O4100_TOT" if dataset == "nrg_cb_cosm" else "O4000")
        if code not in PRODUCTS:
            raise ValueError(f"Unmapped SIEC product {code}")
        flow = native.get("nrg_bal", native.get("stk_flow"))
        original_unit, unit, conversion = native.get("unit"), "kt", {}
        if dataset in ("nrg_ti_oilm", "nrg_te_oilm"):
            metric = "imports" if dataset == "nrg_ti_oilm" else "exports"
        elif dataset == "nrg_cb_oilm":
            if flow not in BALANCES:
                continue
            metric = BALANCES[flow]
        elif dataset == "nrg_stk_oilm":
            if flow not in (
                "STK_CL",
                "STKCL_NAT",
                "STKCL_EUE_NAT",
                "STKCL_EUE_NAT_GOV",
                "STKCL_EUE_NAT_CSE",
                "STKCL_EUE_NAT_EO",
                "STKCL_EUE_NAT_CEO_DIR",
                "STKCL_EUE_ABR_EU_OTH_OA",
                "STKCL_EUE_KFDEU",
                "STKCL_EUE_EU_OTH_IMP",
            ):
                continue
            metric = "stocks"
        elif dataset == "nrg_cb_cosm":
            if native["indic_nrg"] != "VOL_THS_BBL":
                continue
            metric = {"PRD": "production", "IMP": "imports"}[flow]
            original_unit, unit = "KBBL", "kb/d"
            year, month = map(int, native["time"].split("-"))
            conversion = {"days": calendar.monthrange(year, month)[1]}
        else:
            if flow != "STK_EUE_DIR" or original_unit != "NR":
                continue
            metric, unit = "stocks", "days"
        if dataset not in ("nrg_cb_cosm", "nrg_stk_oem") and original_unit != "THS_T":
            raise ValueError("Unexpected Eurostat mass unit")
        source_codes = {k: v for k, v in native.items() if k != "time"}
        key = "/".join(
            [dataset] + [source_codes[d] for d in payload["id"] if d != "time"]
        )
        if key not in grouped:
            product_name = labels.get("siec", {}).get(
                code,
                "Crude oil" if dataset == "nrg_cb_cosm" else "Oil emergency coverage",
            )
            flow_name = labels.get("nrg_bal", labels.get("stk_flow", {})).get(
                flow, flow
            )
            scope = (
                "national" if dataset == "nrg_cb_cosm" else f"eurostat:{flow}:{code}"
            )
            definition = Series(
                "Eurostat",
                key,
                geo_country(geo),
                "oil",
                PRODUCTS[code],
                metric,
                "monthly",
                unit,
                f"{product_name} · {flow_name}",
                scope=scope,
                stale_after_days=120,
                metadata={
                    "dataset": dataset,
                    "native": source_codes,
                    "source_url": API + dataset,
                    "licence": "Eurostat statistical-data reuse with attribution, subject to country and third-party exceptions.",
                    "licence_url": "https://ec.europa.eu/eurostat/help/copyright-notice",
                    "attribution": "Source: Eurostat; processed by oil-data-collectors. Processing is our responsibility; Eurostat is not responsible for these derived presentations.",
                    "definition": flow_name,
                    "product_definition": product_name,
                    "dataset_updated_at": payload.get("updated"),
                    "comparison_note": "Compare definitions and coverage; inland deliveries are not necessarily JODI total demand. Stock ownership and territory may differ.",
                },
            )
            grouped[key] = (definition, [])
        from backend.markets.energy.units import convert

        result = convert(value, original_unit, unit, source="Eurostat", **conversion)
        grouped[key][1].append(
            Observation(
                native["time"],
                result.value,
                value,
                original_unit,
                conversion,
                metadata={"native": native, "status": flag},
            )
        )
    yield from grouped.values()


def load_partners(envelope):
    """Bilateral series of one individual reporter, by partner. Aggregate partners are dropped;
    country and residual partners together reconstruct the reporter's TOTAL where published."""
    dataset, payload, geo = envelope["dataset"], envelope["payload"], envelope["geo"]
    if geo.startswith(("EU", "EA")):
        raise ValueError("Partner detail is collected for individual reporters only")
    if set(payload["id"]) != {"freq", "siec", "partner", "unit", "geo", "time"}:
        raise ValueError("Unexpected Eurostat partner dimensions")
    from backend.markets.energy.units import convert

    metric = "imports" if PARTNER_DATASETS[dataset] == "nrg_ti_oilm" else "exports"
    reporter = geo_country(geo)
    labels = {
        d: payload["dimension"][d]["category"].get("label", {}) for d in payload["id"]
    }
    grouped, totals, sums = {}, {}, {}
    for native, value, flag in cells(payload):
        if native["freq"] != "M":
            continue
        if native["geo"] != geo:
            raise ValueError("Country mismatch")
        code, partner = native["siec"], native["partner"]
        if code not in PARTNER_PRODUCTS:
            raise ValueError(f"Unrequested SIEC product {code}")
        if native["unit"] != "THS_T":
            raise ValueError("Unexpected Eurostat mass unit")
        kind, iso2 = partner_kind(partner)
        if kind == "aggregate":
            if partner == "TOTAL" and value is not None:
                totals[(code, native["time"])] = value
            continue
        if value is not None:
            sums[(code, native["time"])] = sums.get((code, native["time"]), 0.0) + value
        if iso2 == reporter:
            kind, iso2 = (
                "residual",
                None,
            )  # Own-country partner (re-imports/re-exports); no bilateral pair.
        key = "/".join([dataset] + [native[d] for d in payload["id"] if d != "time"])
        if key not in grouped:
            product_name = labels["siec"].get(code, code)
            partner_name = labels["partner"].get(partner, partner)
            definition = Series(
                "Eurostat",
                key,
                reporter,
                "oil",
                PRODUCTS[code],
                metric,
                "monthly",
                "kt",
                f"{product_name} {metric} · {partner_name}",
                origin_country=(iso2 if metric == "imports" else reporter)
                if iso2
                else None,
                destination_country=(reporter if metric == "imports" else iso2)
                if iso2
                else None,
                scope=f"eurostat_bilateral:{code}"
                if iso2
                else f"eurostat_special_partner:{code}",
                stale_after_days=120,
                metadata={
                    "dataset": PARTNER_DATASETS[dataset],
                    "collection": dataset,
                    "native": {k: v for k, v in native.items() if k != "time"},
                    "source_url": API + PARTNER_DATASETS[dataset],
                    "reporter_scope": "individual_country",
                    "partner_code": partner,
                    "partner_label": partner_name,
                    "partner_kind": kind,
                    "partner_basis": "Energy-statistics partner (imports: origin; exports: destination) per the joint IEA/Eurostat/UNECE oil questionnaire; not customs consignment",
                    "licence": "Eurostat statistical-data reuse with attribution, subject to country and third-party exceptions.",
                    "licence_url": "https://ec.europa.eu/eurostat/help/copyright-notice",
                    "attribution": "Source: Eurostat; processed by oil-data-collectors. Processing is our responsibility; Eurostat is not responsible for these derived presentations.",
                    "product_definition": product_name,
                    "dataset_updated_at": payload.get("updated"),
                    "comparison_note": "Individual reporter detail; never add to EU27 aggregates or Comext EU27 extra-EU flows. Some reporters publish only main partners, so a zero is not proof of no trade; partner sums can fall short of the reporter total.",
                },
            )
            grouped[key] = (definition, [])
        result = convert(value, "THS_T", "kt", source="Eurostat")
        grouped[key][1].append(
            Observation(
                native["time"],
                result.value,
                value,
                "THS_T",
                {},
                metadata={"native": native, "status": flag},
            )
        )
    # Before about 2020 some reporters publish "not specified" equal to the whole total beside named partners
    # (NL 2011-12 crude: NSP 4,282 kt = TOTAL, plus 4,884 kt of named partners). Every observation states whether
    # its product-month breakdown reproduces the published TOTAL; nothing is repaired, and an inconsistent month's
    # partner series must not be summed.
    for _, observations in grouped.values():
        for o in observations:
            key = (o.metadata["native"]["siec"], o.period)
            total, parts = totals.get(key), sums.get(key, 0.0)
            o.metadata["breakdown"] = (
                "no_total"
                if total is None
                else "consistent"
                if abs(parts - total) <= BREAKDOWN_TOLERANCE_KT
                else "exceeds_total"
                if parts > total
                else "short_of_total"
            )
            if total is not None:
                o.metadata["reporter_total_kt"] = total
    # Published zero cells for every partner x product are mostly structural; a series with no
    # positive or flagged observation carries no information and stays only in the raw snapshot.
    yield from (
        batch
        for batch in grouped.values()
        if any(o.value or o.metadata["status"] for o in batch[1])
    )
