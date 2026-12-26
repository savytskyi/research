"""Reviewed allowlist; units retain the WDI price basis and physical scale."""

# id: (title, unit, metric). No discovery/import of arbitrary WDI series.
INDICATORS = {
    "IS.AIR.DPRT": ("Registered-carrier departures worldwide", "departures", "flights"),
    "SP.POP.TOTL": ("Population", "people", "population"),
    "SP.URB.TOTL": ("Urban population", "people", "population"),
    "SP.URB.TOTL.IN.ZS": ("Urban population share", "%", "population"),
    "NY.GDP.MKTP.CD": ("GDP (current US$, nominal)", "USD", "gdp"),
    "NY.GDP.MKTP.KD": ("GDP (constant 2015 US$)", "constant 2015 USD", "gdp"),
    "NY.GDP.MKTP.KD.ZG": ("Real GDP growth", "%", "gdp_growth"),
    "NY.GDP.PCAP.KD": (
        "GDP per capita (constant 2015 US$)",
        "constant 2015 USD/person",
        "gdp",
    ),
    "IS.AIR.PSGR": ("Air passengers carried", "passengers", "transport_activity"),
    "IS.AIR.GOOD.MT.K1": ("Air freight", "million tonne-km", "transport_activity"),
    "IS.SHP.GOOD.TU": ("Container port traffic", "TEU", "port_activity"),
    "IS.RRS.GOOD.MT.K6": ("Rail freight", "million tonne-km", "transport_activity"),
    "IS.ROD.GOOD.MT.K6": (
        "Road freight (sparse historical coverage)",
        "million tonne-km",
        "transport_activity",
    ),
    "IS.RRS.TOTL.KM": ("Rail network route length", "km", "transport_activity"),
    "NV.IND.TOTL.KD": (
        "Industry including construction value added (constant 2015 US$)",
        "constant 2015 USD",
        "industrial_activity",
    ),
    "NV.IND.MANF.KD": (
        "Manufacturing value added (constant 2015 US$)",
        "constant 2015 USD",
        "industrial_activity",
    ),
    "NV.IND.MANF.KD.ZG": (
        "Manufacturing value added growth",
        "%",
        "industrial_activity",
    ),
    "NE.CON.PRVT.KD": (
        "Household consumption expenditure (constant 2015 US$)",
        "constant 2015 USD",
        "gdp",
    ),
    "NE.GDI.FTOT.KD": (
        "Gross fixed capital formation (constant 2015 US$)",
        "constant 2015 USD",
        "gdp",
    ),
    "EG.USE.PCAP.KG.OE": (
        "Energy use per capita",
        "kg oil equivalent/person",
        "consumption_per_capita",
    ),
    "EG.EGY.PRIM.PP.KD": (
        "Primary energy intensity (2021 PPP GDP)",
        "MJ/2021 PPP USD",
        "consumption_per_gdp",
    ),
    "FP.CPI.TOTL.ZG": ("Consumer price inflation (annual %)", "%", "inflation"),
    "SL.UEM.TOTL.ZS": (
        "Unemployment (% of labor force, modeled ILO estimate)",
        "%",
        "employment",
    ),
    "SL.EMP.TOTL.SP.ZS": (
        "Employment-to-population ratio (age 15+, modeled ILO estimate)",
        "%",
        "employment",
    ),
    "FS.AST.PRVT.GD.ZS": (
        "Domestic credit to the private sector (% of GDP)",
        "%",
        "credit",
    ),
    "GC.DOD.TOTL.GD.ZS": ("Central government debt (% of GDP)", "%", "public_finance"),
    "NE.TRD.GNFS.ZS": (
        "Trade in goods and services (% of GDP)",
        "%",
        "international_trade",
    ),
    "FR.INR.RINR": ("Real lending interest rate (GDP deflator adjusted)", "%", "rate"),
    "FM.LBL.BMNY.GD.ZS": ("Broad money (% of GDP)", "%", "money_supply"),
    "FM.LBL.BMNY.ZG": ("Broad money growth", "%", "money_supply"),
    "FD.AST.PRVT.GD.ZS": (
        "Domestic credit to private sector by banks (% of GDP)",
        "%",
        "credit",
    ),
    "GC.NLD.TOTL.GD.ZS": (
        "Government net lending / net borrowing (% of GDP)",
        "%",
        "public_finance",
    ),
    "GC.REV.XGRT.GD.ZS": (
        "Government revenue excluding grants (% of GDP)",
        "%",
        "public_finance",
    ),
    "BN.CAB.XOKA.GD.ZS": (
        "Current account balance (% of GDP)",
        "%",
        "international_trade",
    ),
    "NE.EXP.GNFS.ZS": (
        "Exports of goods and services (% of GDP)",
        "%",
        "international_trade",
    ),
    "NE.IMP.GNFS.ZS": (
        "Imports of goods and services (% of GDP)",
        "%",
        "international_trade",
    ),
    "NE.CON.PRVT.KD.ZG": (
        "Real household consumption expenditure growth",
        "%",
        "gdp_growth",
    ),
    "NE.GDI.FTOT.KD.ZG": (
        "Real gross fixed capital formation growth",
        "%",
        "gdp_growth",
    ),
}

# Road freight is retained only in the official Africa Development Indicators.
SOURCES = {"IS.ROD.GOOD.MT.K6": 11}

# Publish only provider-defined aggregates for the reviewed Macro comparison indicators.
MACRO_AGGREGATES = {"WLD": "World", "EMU": "Euro area", "EUU": "European Union"}
MACRO_AGGREGATE_INDICATORS = {
    "FP.CPI.TOTL.ZG",
    "SL.UEM.TOTL.ZS",
    "SL.EMP.TOTL.SP.ZS",
    "NY.GDP.MKTP.KD.ZG",
    "NV.IND.MANF.KD.ZG",
    "NE.CON.PRVT.KD",
    "FS.AST.PRVT.GD.ZS",
    "GC.DOD.TOTL.GD.ZS",
    "NE.TRD.GNFS.ZS",
    "FM.LBL.BMNY.GD.ZS",
    "FM.LBL.BMNY.ZG",
    "FD.AST.PRVT.GD.ZS",
    "GC.NLD.TOTL.GD.ZS",
    "GC.REV.XGRT.GD.ZS",
    "BN.CAB.XOKA.GD.ZS",
    "NE.EXP.GNFS.ZS",
    "NE.IMP.GNFS.ZS",
    "NE.CON.PRVT.KD.ZG",
    "NE.GDI.FTOT.KD.ZG",
}


def aggregate_codes(indicator):
    if indicator == "IS.AIR.DPRT":
        return ["WLD"]
    return sorted(MACRO_AGGREGATES) if indicator in MACRO_AGGREGATE_INDICATORS else []


def aggregate_region(indicator, code):
    if indicator == "IS.AIR.DPRT" and code == "WLD":
        return "World"
    return (
        MACRO_AGGREGATES.get(code) if indicator in MACRO_AGGREGATE_INDICATORS else None
    )
