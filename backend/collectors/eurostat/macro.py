"""Reviewed Eurostat macro slices. Each snapshot contains all reported geographies."""

from backend.markets.energy.models import Observation, Series
from backend.collectors.eurostat.jsonstat import API, cells, geo_country

# binding: upstream dataset, singleton dimensions, display unit, metric, title
MACRO = {
    "hicp": (
        "prc_hicp_minr",
        {"freq": "M", "unit": "RCH_A", "coicop18": "TOTAL"},
        "%",
        "inflation",
        "HICP inflation, year over year",
    ),
    "hicp_legacy": (
        "prc_hicp_manr",
        {"freq": "M", "unit": "RCH_A", "coicop": "CP00"},
        "%",
        "inflation",
        "HICP inflation, year over year (archived classification)",
    ),
    "consumer_confidence": (
        "ei_bsco_m",
        {"freq": "M", "indic": "BS-CSMCI", "s_adj": "SA", "unit": "BAL"},
        "pp",
        "business_survey",
        "Consumer confidence (DG ECFIN)",
    ),
    "une_rt_m": (
        "une_rt_m",
        {"freq": "M", "unit": "PC_ACT", "s_adj": "SA", "age": "TOTAL", "sex": "T"},
        "%",
        "employment",
        "Unemployment rate, seasonally adjusted",
    ),
    "real_gdp": (
        "namq_10_gdp",
        {"freq": "Q", "unit": "CLV_PCH_SM", "s_adj": "SCA", "na_item": "B1GQ"},
        "%",
        "gdp_growth",
        "Real GDP growth, year over year",
    ),
    "real_consumption": (
        "namq_10_gdp",
        {"freq": "Q", "unit": "CLV_PCH_SM", "s_adj": "SCA", "na_item": "P31_S14_S15"},
        "%",
        "gdp_growth",
        "Real household and nonprofit consumption growth, year over year",
    ),
    "sts_inpr_m": (
        "sts_inpr_m",
        {"freq": "M", "unit": "I21", "s_adj": "SCA", "nace_r2": "C", "indic_bt": "PRD"},
        "index",
        "industrial_activity",
        "Manufacturing production, 2021 = 100",
    ),
    "sts_trtu_m": (
        "sts_trtu_m",
        {
            "freq": "M",
            "unit": "I21",
            "s_adj": "SCA",
            "nace_r2": "G47",
            "indic_bt": "VOL_SLS",
        },
        "index",
        "retail_sales",
        "Retail trade volume, 2021 = 100",
    ),
    "prc_hpi_q": (
        "prc_hpi_q",
        {"freq": "Q", "unit": "RCH_A", "purchase": "TOTAL"},
        "%",
        "housing",
        "House price growth, year over year",
    ),
    "irt_lt_mcby_m": (
        "irt_lt_mcby_m",
        {"freq": "M", "int_rt": "MCBY"},
        "%",
        "rate",
        "Long-term government bond yield (Maastricht criterion)",
    ),
    "gov_10q_ggdebt": (
        "gov_10q_ggdebt",
        {"freq": "Q", "unit": "PC_GDP", "sector": "S13", "na_item": "GD"},
        "%",
        "public_finance",
        "General government gross debt (% of GDP)",
    ),
}

AGGREGATES = {
    "EA": "Euro area",
    "EA21": "Euro area (21)",
    "EA20": "Euro area (20)",
    "EA19": "Euro area (19)",
    "EU27_2020": "European Union (27)",
}


def load(envelope):
    dataset, payload = envelope["dataset"], envelope["payload"]
    upstream, filters, unit, metric, title = MACRO[dataset]
    if set(payload["id"]) != {*filters, "geo", "time"}:
        raise ValueError(f"Unexpected Eurostat dimensions: {dataset}")
    frequency = {"M": "monthly", "Q": "quarterly"}[filters["freq"]]
    grouped = {}
    for native, value, flag in cells(payload):
        if any(native[key] != code for key, code in filters.items()):
            raise ValueError(f"Unexpected Eurostat dimension value: {native}")
        geo = native["geo"]
        region = AGGREGATES.get(geo)
        try:
            country = None if region else geo_country(geo)
        except ValueError:
            continue
        grouped.setdefault((country, region, geo), []).append(
            Observation(
                native["time"],
                value,
                value,
                unit,
                {},
                metadata={"native": native, "status": flag},
            )
        )
    for (country, region, geo), points in grouped.items():
        if not any(point.value is not None for point in points):
            continue
        yield (
            Series(
                "Eurostat",
                dataset,
                country,
                "economy",
                "economy",
                metric,
                frequency,
                unit,
                title,
                region=region,
                scope=f"eurostat:macro:{dataset}",
                stale_after_days=110 if frequency == "monthly" else 200,
                metadata={
                    "dataset": upstream,
                    "native": {**filters, "geo": geo},
                    "source_url": f"https://ec.europa.eu/eurostat/databrowser/view/{upstream}/default/table",
                    "api_url": API + upstream,
                    "dataset_updated_at": payload.get("updated"),
                    "source_organization": "Eurostat",
                },
            ),
            points,
        )
