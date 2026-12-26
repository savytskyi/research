"""Reviewed BIS and ECB liquidity bindings for the existing SDMX collector."""

from datetime import datetime

BIS_API = "https://stats.bis.org/api/v1/data/BIS,"
ECB_API = "https://data-api.ecb.europa.eu/service/data/"
BANKS = {"US": "USD", "XM": "EUR", "JP": "JPY", "CN": "CNY", "GB": "GBP"}
CBTA = "WS_CBTA"
GLI = "WS_GLI"
CREDIT = {"USD": "the U.S.", "EUR": "the euro area", "JPY": "Japan"}
BSI = "BSI.M.U2.Y.V."
ECB_MONEY = {
    f"{BSI}{item}.X.1.U2.2300.Z01.E": ("EUR", "6", "million EUR", "money_supply")
    for item in ("M10", "M20")
}
ECB_GROWTH = {
    f"{BSI}{item}.X.I.U2.2300.Z01.A": ("PCCH", "0", "%", "money_supply")
    for item in ("M10", "M20")
}
ECB_GROWTH.update(
    {
        "BSI.M.U2.N.A.A20.A.I.U2.2240.Z01.A": ("PCCH", "0", "%", "credit"),
        "BSI.M.U2.N.A.L20.A.I.U2.2250.Z01.A": ("PCCH", "0", "%", "stocks"),
    }
)
APP_PROGRAMMES = ("PSPP", "CSPP", "CBPP3", "ABSPP")
APP_PREFIX = "OMO.M.I9.P."
ECB_PURCHASES = {
    f"{APP_PREFIX}{programme}._Z.{measure}._Z.EUR": ("EUR", "6", "million EUR", metric)
    for programme in APP_PROGRAMMES
    for measure, metric in (("MNP", "stock_change"), ("HLD", "stocks"))
}
ECB_STRESS = "CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX"
ECB_HOLDINGS = "ILM.W.U2.C.A070100.U2.EUR"
ECB_COST = "MIR.M.U2.B.A2A.A.R.A.2240.EUR.P"
ECB_DEFINITIONS = {
    **ECB_MONEY,
    **ECB_GROWTH,
    **ECB_PURCHASES,
    ECB_STRESS: ("PURE_NUMB", "0", "index", "financial_conditions"),
    ECB_HOLDINGS: ("EUR", "6", "million EUR", "stocks"),
    ECB_COST: ("PCPA", "0", "%", "rate"),
}


def ecb_url(key):
    flow, series = key.split(".", 1)
    return f"{ECB_API}{flow}/{series}"


DATASETS = {
    "central_bank_assets": (
        "BIS",
        f"{BIS_API}{CBTA},1.0/M.{'+'.join(BANKS)}.B.XDC+USD..B",
        "monthly",
    ),
    "global_liquidity": (
        "BIS",
        f"{BIS_API}{GLI},1.0/Q.USD+EUR+JPY.3P.N.A.I.B.USD+EUR+JPY+771",
        "quarterly",
    ),
    "euro_money_stocks": ("ECB", ecb_url(f"{BSI}M10+M20.X.1.U2.2300.Z01.E"), "monthly"),
    "euro_money_growth": ("ECB", ecb_url(f"{BSI}M10+M20.X.I.U2.2300.Z01.A"), "monthly"),
    "euro_bank_lending": (
        "ECB",
        ecb_url("BSI.M.U2.N.A.A20.A.I.U2.2240.Z01.A"),
        "monthly",
    ),
    "euro_bank_deposits": (
        "ECB",
        ecb_url("BSI.M.U2.N.A.L20.A.I.U2.2250.Z01.A"),
        "monthly",
    ),
    "eurosystem_securities": ("ECB", ecb_url(ECB_HOLDINGS), "weekly"),
    "euro_financial_stress": ("ECB", ecb_url(ECB_STRESS), "daily"),
    "euro_corporate_borrowing": ("ECB", ecb_url(ECB_COST), "monthly"),
    "euro_asset_purchases": (
        "ECB",
        ecb_url(f"{APP_PREFIX}{'+'.join(APP_PROGRAMMES)}._Z.HLD+MNP._Z.EUR"),
        "monthly",
    ),
}

ECB_KEYS = {
    "euro_money_stocks": set(ECB_MONEY),
    "euro_money_growth": {key for key in ECB_GROWTH if key.startswith(BSI)},
    "euro_bank_lending": {"BSI.M.U2.N.A.A20.A.I.U2.2240.Z01.A"},
    "euro_bank_deposits": {"BSI.M.U2.N.A.L20.A.I.U2.2250.Z01.A"},
    "eurosystem_securities": {ECB_HOLDINGS},
    "euro_financial_stress": {ECB_STRESS},
    "euro_corporate_borrowing": {ECB_COST},
    "euro_asset_purchases": set(ECB_PURCHASES),
}


def definition(dataset, row):
    """Return the publisher identity and catalog metadata, validating the source units."""
    if dataset == "central_bank_assets":
        freq, area, method, measure, currency, transform = (
            row[key]
            for key in (
                "FREQ",
                "REF_AREA",
                "COMP_METHOD",
                "UNIT_MEASURE",
                "CURRENCY",
                "TRANSFORMATION",
            )
        )
        if (freq, method, transform, row["UNIT_MULT"]) != (
            "M",
            "B",
            "B",
            "9",
        ) or area not in BANKS:
            raise ValueError("Unexpected BIS central bank assets dimensions")
        if (measure, currency) not in {("XDC", BANKS[area]), ("USD", "_Z")}:
            raise ValueError("Unexpected BIS central bank assets currency")
        key = ".".join((freq, area, method, measure, currency, transform))
        code = f"{CBTA}.{key}"
        unit = f"billion {currency if measure == 'XDC' else 'USD'}"
        return key, dict(
            code=code,
            country=area if area != "XM" else None,
            region="Euro area" if area == "XM" else None,
            metric="stocks",
            unit=unit,
            native_unit=measure,
            unit_multiplier=9,
            native_key=key,
            title=row["TITLE"],
            source_organization=row["COMPILING_ORG"],
            definition=row["DATA_COMP"],
            coverage=row["COVERAGE"],
            breaks=row["SUPP_INFO_BREAKS"],
            source_url=f"https://data.bis.org/topics/CBTA/BIS,WS_CBTA,1.0/{key}",
        )
    if dataset == "global_liquidity":
        dimensions = tuple(
            row[key]
            for key in (
                "FREQ",
                "CURR_DENOM",
                "BORROWERS_CTY",
                "BORROWERS_SECTOR",
                "LENDERS_SECTOR",
                "L_POS_TYPE",
                "L_INSTR",
                "UNIT_MEASURE",
            )
        )
        freq, currency, *_, measure = dimensions
        if (
            currency not in CREDIT
            or dimensions[2:7] != ("3P", "N", "A", "I", "B")
            or freq != "Q"
        ):
            raise ValueError("Unexpected BIS global liquidity dimensions")
        if (measure, row["UNIT_MULT"]) not in {(currency, "6"), ("771", "0")}:
            raise ValueError("Unexpected BIS global liquidity unit")
        key = ".".join(dimensions)
        unit = "%" if measure == "771" else f"million {currency}"
        return key, dict(
            code=f"{GLI}.{key}",
            country=None,
            region="World",
            metric="credit",
            unit=unit,
            native_unit=measure,
            unit_multiplier=int(row["UNIT_MULT"]),
            native_key=key,
            title=f"{currency} credit to non-banks outside {CREDIT[currency]}"
            + (" · annual growth" if measure == "771" else ""),
            source_organization="Bank for International Settlements",
            definition=row["TITLE"],
            source_url=f"https://data.bis.org/topics/GLI/BIS,WS_GLI,1.0/{key}",
        )
    key = row["KEY"]
    if key not in ECB_KEYS[dataset]:
        raise ValueError("Unexpected ECB liquidity series key")
    native_unit, mult, unit, metric = ECB_DEFINITIONS[key]
    if (row["UNIT"], row["UNIT_MULT"], row["FREQ"]) != (
        native_unit,
        mult,
        key.split(".")[1],
    ):
        raise ValueError("Unexpected ECB liquidity series unit or frequency")
    return key, dict(
        code=key,
        country=None,
        region="Euro area",
        metric=metric,
        unit=unit,
        title=row["TITLE"],
        native_key=key,
        native_unit=native_unit,
        unit_multiplier=int(mult),
        source_organization="European Central Bank",
        definition=row["TITLE_COMPL"],
        source_url=f"https://data.ecb.europa.eu/data/datasets/{key.split('.')[0]}/{key}",
    )


def weekly_period(value):
    """ECB ISO weeks use the Monday period label in the catalog."""
    return datetime.strptime(f"{value}-1", "%G-W%V-%u").date().isoformat()
