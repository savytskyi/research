"""Strict native-definition parsers. No inferred ownership or mass/volume ratios."""

import csv
import io
import math
import re
import unicodedata
import zipfile
from datetime import datetime
import openpyxl

CA_PRODUCTS = {
    "Asphalt": "petroleum_bitumen",
    "Aviation gasoline blending components": "aviation_gasoline_blending",
    "Distillate fuel oil": "diesel_gasoil",
    "Finished aviation gasoline": "aviation_gasoline",
    "Finished motor gasoline": "gasoline",
    "Finished petroleum products": "total_petroleum_products",
    "Fuel ethanol": "fuel_ethanol",
    "Kerosene": "other_kerosene",
    "Kerosene-type jet fuel": "jet_kerosene",
    "Lubricants": "lubricants",
    "Miscellaneous products": "other_products",
    "Motor gasoline blending components": "gasoline_blending",
    "Other hydrocarbons": "other_hydrocarbons",
    "Other liquids": "other_liquids",
    "Petrochemical feedstocks": "petrochemical_feedstocks",
    "Petroleum coke": "petroleum_coke",
    "Refinery olefins": "liquefied_olefins",
    "Renewable fuels": "biofuels",
    "Renewable fuels except fuel ethanol": "biofuels_except_ethanol",
    "Residual fuel oil": "fuel_oil",
    "Special naphthas": "naphtha",
    "Still gas": "refinery_gas",
    "Unfinished oils": "unfinished_oils",
    "Waxes": "petroleum_waxes",
}


def numeric(value, negative=False):
    if value is None or str(value).strip() in (
        "",
        "[x]",
        "..",
        "x",
        "F",
        "--",
        "…",
        "-",
        "－",
        "n.a.",
    ):
        return None
    number = float(value)
    if not math.isfinite(number) or (number < 0 and not negative):
        raise ValueError(f"Invalid stock value: {value!r}")
    return number


def series(code, product, title, unit, scope, points, **metadata):
    return dict(
        code=code,
        product=product,
        title=title,
        unit=unit,
        scope=scope,
        metric=metadata.pop("metric", "stocks"),
        frequency="monthly",
        points=points,
        metadata=metadata,
    )


def canada_products(content):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        rows = csv.DictReader(
            io.TextIOWrapper(z.open("25100081.csv"), encoding="utf-8-sig")
        )
        grouped = {}
        for row in rows:
            if (
                row["GEO"] != "Canada"
                or row["Supply and disposition"] != "Ending stocks"
            ):
                continue
            if (
                row["Products"] not in CA_PRODUCTS
                or row["Unit of measure"] != "Cubic metres"
                or row["SCALAR_FACTOR"] != "units"
            ):
                raise ValueError("Unexpected Canadian stock product/unit/scalar")
            datetime.strptime(row["REF_DATE"], "%Y-%m")
            grouped.setdefault(row["Products"], []).append(
                dict(period=row["REF_DATE"], value=numeric(row["VALUE"]), native=row)
            )
    if set(grouped) != set(CA_PRODUCTS):
        raise ValueError("Incomplete Canadian national stock category set")
    return [
        series(
            "25100081/" + p,
            CA_PRODUCTS[p],
            "Canada ending stocks: " + p,
            "m3 oil",
            "statcan:25100081:ending_stocks:" + p,
            points,
            definition="Monthly ending stocks reported by the petroleum supply/disposition survey. Overlapping finished-product totals and components remain separate; cubic metres, not tonnes.",
            ownership="not separately identified",
        )
        for p, points in sorted(grouped.items())
    ]


def canada_transport(content):
    products = {
        "Crude oil and equivalents": "crude_and_equivalents",
        "Hydrocarbon Gas Liquids (HGLs) and Refined Petroleum Products (RPPs)": "hgl_refined_products",
    }
    grouped = {}
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        rows = csv.DictReader(
            io.TextIOWrapper(z.open("25100075.csv"), encoding="utf-8-sig")
        )
        for row in rows:
            if row["GEO"] != "Canada" or row["Inventories"] != "Closing inventories":
                continue
            if (
                row["UOM"] != "Cubic metres"
                or row["SCALAR_FACTOR"].strip() != "units"
                or row["Products"] not in products
            ):
                raise ValueError("Canadian transporter stock schema changed")
            datetime.strptime(row["REF_DATE"], "%Y-%m")
            key = (row["Mode of transport"], row["Products"])
            grouped.setdefault(key, []).append(
                dict(period=row["REF_DATE"], value=numeric(row["VALUE"]), native=row)
            )
    if {p for _, p in grouped} != set(products):
        raise ValueError("Incomplete Canadian transporter stock products")
    return [
        series(
            "25100075/" + mode + "/" + p,
            products[p],
            "Canada " + mode + " closing inventories: " + p,
            "m3 oil",
            "statcan:25100075:" + mode + ":" + p,
            values,
            definition="Domestic transporter survey, "
            + mode
            + ". Crude oil and equivalents includes condensate/pentanes plus; HGL/refined-products aggregate is not total petroleum products. Do not add to refinery/disposition stocks or call national total.",
            ownership="not separately identified",
        )
        for (mode, p), values in sorted(grouped.items())
    ]


UK_COLUMNS = [
    ("Refinery crude", "crude", "refinery"),
    ("Refinery process oils", "refinery_feedstocks", "refinery"),
    ("Total refinery stocks", "crude_and_feedstocks", "refinery"),
    ("Terminal crude", "crude", "pipeline_terminal"),
    ("Terminal process oils", "refinery_feedstocks", "pipeline_terminal"),
    ("Total terminal stocks", "crude_and_feedstocks", "pipeline_terminal"),
    ("Offshore crude stocks", "crude", "ukcs_offshore"),
    ("Primary net bilaterals", "crude_and_feedstocks", "net_bilateral"),
    ("Total primary stocks", "crude_and_feedstocks", "including_bilateral"),
    ("Petrol", "gasoline", "product"),
    ("White diesel", "road_diesel", "product"),
    ("Red diesel (Gas oil)", "diesel_gasoil", "red_diesel"),
    ("Total diesel/ gas oil stocks", "diesel_gasoil", "product"),
    ("Jet fuel", "jet_kerosene", "product"),
    ("Burning oil", "other_kerosene", "product"),
    ("Total kerosene stocks", "total_kerosene", "product"),
    ("Other products", "other_products", "product"),
    ("Product net bilaterals", "total_petroleum_products", "net_bilateral"),
    ("Total product stocks", "total_petroleum_products", "including_bilateral"),
    ("Total net bilaterals", "total_oil", "net_bilateral"),
    ("Total stocks in UK", "total_oil", "territorial"),
    ("Total stocks", "total_oil", "including_bilateral"),
]


def _uk_label(text):
    """Header text without note markers or the publisher's shifting spaces around slashes."""
    return re.sub(r"\s*/\s*", "/", re.sub(r"\s*\[note \d+\]", "", str(text))).strip()


def uk_stocks(content):
    workbook = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    rows = list(workbook["Month"].values)
    if "thousand tonnes" not in str(rows[0][0]):
        raise ValueError("UK stock unit changed")
    header = [_uk_label(x) if x is not None else "" for x in rows[6][1:]]
    # Trailing blank columns (the 2026-10-30 workbook added two) are not a schema change as long
    # as no row puts a value in them; any named or populated extra column still fails closed.
    width = len(UK_COLUMNS)
    if (
        header[:width] != [_uk_label(x[0]) for x in UK_COLUMNS]
        or any(header[width:])
        or any(cell not in (None, "") for row in rows[6:] for cell in row[width + 1 :])
    ):
        raise ValueError("UK monthly stock schema changed")
    notes = "\n".join(
        str(x) for row in workbook["Notes"].values for x in row if x is not None
    )
    points = [[] for _ in UK_COLUMNS]
    for row in rows[7:]:
        if not row[0]:
            continue
        label = re.sub(r"\s*\[.*?\]", "", str(row[0])).strip()
        try:
            period = datetime.strptime(label, "%B %Y").strftime("%Y-%m")
        except ValueError:
            # Footnotes are not observations. Unexpected dated rows fail closed.
            if re.search(r"\d{4}", label):
                raise
            continue
        for i, (_, _, scope) in enumerate(UK_COLUMNS):
            points[i].append(
                dict(
                    period=period,
                    value=numeric(row[i + 1], scope == "net_bilateral"),
                    native={"period_label": row[0], "value": row[i + 1]},
                )
            )
    if len(points[0]) < 12:
        raise ValueError("Incomplete UK stock history")
    return [
        series(
            "ET3.11/" + title,
            product,
            "UK " + title,
            "kt",
            "desnz:ET3.11:" + scope + ":" + title,
            values,
            metric="stock_adjustment" if scope == "net_bilateral" else "stocks",
            definition=(
                "Net bilateral adjustment: stocks held abroad for UK minus stocks held in UK for foreign countries; may be negative; not a physical stock level."
                if scope == "net_bilateral"
                else "End-of-month petroleum stocks, native thousand tonnes. "
                + scope.replace("_", " ")
                + ". Source notes retained; overlapping components/totals must not be summed."
            ),
            inventory_measure="reported stocks including net bilaterals"
            if scope == "including_bilateral"
            else None,
            notes=notes,
            ownership="not separately identified",
        )
        for (title, product, scope), values in zip(UK_COLUMNS, points)
    ]


AU_PRODUCTS = [
    ("Crude oil and refinery feedstocks", "crude_and_feedstocks"),
    ("LPG", "lpg"),
    ("Automotive gasoline", "gasoline"),
    ("Aviation gasoline", "aviation_gasoline"),
    ("Aviation turbine fuel", "jet_kerosene"),
    ("Diesel oil", "diesel_gasoil"),
    ("Fuel oil", "fuel_oil"),
    ("Lubricating oils, greases & basestocks", "lubricants"),
    ("Other products", "other_products"),
]


def australia_stocks(content):
    workbook = openpyxl.load_workbook(
        io.BytesIO(content), data_only=True, read_only=True
    )
    licence = "\n".join(
        str(x) for row in workbook["Copyright "].values for x in row if x is not None
    )
    if "Creative Commons Attribution 4.0 International" not in licence:
        raise ValueError("Australian workbook licence changed; review before reuse")
    notes = {
        row[0]: str(row[2])
        for row in workbook["Data sources and notes"].values
        if row[0] and len(row) > 2
    }
    sheets = [
        (
            "Stock volume by product",
            [p + " (ML)" for p, _ in AU_PRODUCTS] + ["Total stocks COE (ML)"],
            [p for _, p in AU_PRODUCTS] + ["total_oil"],
            "m3 oil",
            1000,
            "Stocks of petroleum",
        ),
        (
            "Stock mass by product",
            [p + " (kT)" for p, _ in AU_PRODUCTS] + ["Total stocks COE (kT)"],
            [p for _, p in AU_PRODUCTS] + ["total_oil"],
            "kt",
            1,
            "Stocks of petroleum",
        ),
        (
            "Consumption cover",
            [p + " (days)" for p, _ in AU_PRODUCTS]
            + ["Total product stocks COE (days)"],
            [p for _, p in AU_PRODUCTS] + ["total_oil"],
            "days",
            1,
            "Petroleum consumption cover",
        ),
        (
            "IEA days net import cover",
            ["Daily Net Imports (kT/day)", "IEA days of net import coverage"],
            [None, "total_oil"],
            "days",
            1,
            "IEA Petroleum net import cover",
        ),
        (
            "Stock volume incl. on the way",
            [
                "On land in Australia and in Domestic waters (ML)",
                "Onboard vessels at sea destined for Australia (ML)",
                "Overseas and awaiting delivery to Australia (ML)",
                "Held for the Australian market in Australia and overseas (ML)",
                "Held for the Australian market in Australia and overseas COE (ML)",
            ],
            ["total_oil"] * 5,
            "m3 oil",
            1000,
            "Petroleum stocks in and on the way to Australia",
        ),
        (
            "Stock IEA days incl. on the way",
            [
                "IEA Days of Net Import Coverage (days)",
                "Onboard vessels at sea destined for Australia (days)",
                "Overseas and awaiting delivery to Australia (days)",
                "Held for the Australian market in Australia and overseas (days)",
            ],
            ["total_oil"] * 4,
            "days",
            1,
            "Petroleum stocks in and on the way to Australia",
        ),
    ]
    out = []
    for sheet, headers, products, unit, factor, note in sheets:
        rows = list(workbook[sheet].values)
        if list(rows[0]) != ["Month"] + headers or note not in notes:
            raise ValueError("Australian inventory sheet schema changed: " + sheet)
        for index, (header, product) in enumerate(zip(headers, products), 1):
            if product is None:
                continue  # Published denominator is provenance, not an inventory.
            points = []
            for row in rows[1:]:
                if not isinstance(row[0], datetime) or row[0].day != 1:
                    raise ValueError("Invalid Australian monthly inventory date")
                value = numeric(row[index])
                points.append(
                    dict(
                        period=row[0].strftime("%Y-%m"),
                        value=None if value is None else value * factor,
                        original_value=value,
                        original_unit="ML"
                        if factor == 1000
                        else "kT"
                        if unit == "kt"
                        else "days",
                        conversion={
                            "factor": factor,
                            "method": "native reported scale; no density inference",
                        },
                        native=dict(
                            zip(
                                ["Month"] + headers,
                                [row[0].isoformat()] + list(row[1:]),
                            )
                        ),
                    )
                )
            measure = (
                "reported consumption cover"
                if sheet == "Consumption cover"
                else "reported net-import cover including on-the-way scope"
                if sheet == "Stock IEA days incl. on the way"
                else "reported IEA net-import cover"
                if unit == "days"
                else "reported crude-oil-equivalent stocks"
                if "COE" in header
                else "reported stocks including on-the-way scope"
                if "incl. on the way" in sheet
                else "physical closing stocks"
            )
            out.append(
                series(
                    "APS/" + sheet + "/" + header,
                    product,
                    "Australia " + sheet + ": " + header,
                    unit,
                    "aps:" + sheet + ":" + header,
                    points,
                    definition=notes[note],
                    inventory_measure=measure,
                    ownership="not separately identified",
                    licence=licence,
                )
            )
    return out


def japan_reserves(content):
    from pypdf import PdfReader

    try:
        text = PdfReader(io.BytesIO(content)).pages[0].extract_text()
    except UnicodeError:
        text = ""
    if not re.search(
        r"(令和|平成)(元|\d+)年(\d+)月末現在",
        re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)),
    ):
        # One official 2006 bulletin uses a legacy CMap (90msp-RKSJ-H) pypdf cannot decode: older pypdf
        # raised UnicodeError, 6.x returns mojibake. pdfplumber reads it.
        import pdfplumber

        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = pdf.pages[0].extract_text() or ""
    text = unicodedata.normalize("NFKC", text)
    compact = re.sub(r"\s+", "", text).replace(",", "")
    if re.search(r"油\d+万kl原", compact):
        # Some older files put the first glyph of 原油 after the quantity in
        # PDF content-stream order. Recover reading order from page geometry.
        import pdfplumber

        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = unicodedata.normalize("NFKC", pdf.pages[0].extract_text())
        compact = re.sub(r"\s+", "", text).replace(",", "")
    # Observation month is in the text, not the publication month on e-Stat.
    match = re.search(r"(令和|平成)(元|\d+)年(\d+)月末現在", compact)
    if not match:
        raise ValueError("Japan reserve observation month not found")
    year = (2018 if "令" in match[1] else 1988) + (
        1 if match[2] == "元" else int(match[2])
    )
    period = f"{year:04}-{int(match[3]):02}"
    datetime.strptime(period, "%Y-%m")
    start = compact.find("国家備蓄", match.end())
    if start < 0:
        raise ValueError("Japan reserve table not found")
    stop = compact.find("(注)", start)
    table = compact[start:stop]
    labels = [
        ("国家備蓄", "government / strategic"),
        ("民間備蓄", "obligated industry (may include emergency stocks)"),
        ("産油国共同備蓄", "producer-country joint stockpiles"),
        ("合計", "combined reported stockpile categories"),
    ]
    labels = [(label, owner) for label, owner in labels if label in table]
    if not {"国家備蓄", "民間備蓄", "合計"}.issubset({label for label, _ in labels}):
        raise ValueError("Japan core stockpile categories missing")
    english = {
        "国家備蓄": "government strategic",
        "民間備蓄": "obligated industry",
        "産油国共同備蓄": "producer-country joint",
        "合計": "combined reported stockpiles",
    }
    out = []
    for i, (label, owner) in enumerate(labels):
        block = re.search(
            re.escape(label)
            + r"(.*?)(?="
            + ("|".join(re.escape(x[0]) for x in labels[i + 1 :]) or r"\Z")
            + r")",
            table,
        )
        if not block:
            raise ValueError(f"Japan ownership category missing: {label}")
        value = block[1]
        days = re.findall(r"(\d+)日分", value)
        volumes = re.findall(r"(?:原油|製品|合計)?(\d+)万k[lｌ]", value, re.I)
        physical = re.findall(r"(原油|製品|合計)(\d+)万k[lｌ]", value, re.I)
        if len(days) not in (1, 2) or not volumes or (label != "合計" and not physical):
            raise ValueError(f"Japan reserve table layout changed: {label}")
        quantities = [
            (
                "act_cover",
                "total_oil",
                "days",
                int(days[0]),
                "Reported cover under Japanese stockpiling law, domestic consumption basis.",
            ),
            (
                "product_equivalent",
                "total_oil",
                "m3 oil",
                int(volumes[0]) * 10000,
                "Reported product-equivalent volume; not physical crude or product barrels.",
            ),
        ]
        if len(days) == 2:
            quantities.append(
                (
                    "iea_cover",
                    "total_oil",
                    "days",
                    int(days[1]),
                    "Japan-reported IEA-basis cover, includes petroleum gas; source warns it can differ from IEA published figures. Not reported in older bulletins; absence is not zero.",
                )
            )
        quantities += [
            (
                "physical_" + p,
                {
                    "原油": "crude",
                    "製品": "total_petroleum_products",
                    "合計": "total_oil",
                }[p],
                "m3 oil",
                int(v) * 10000,
                "Reported actual held volume, native ten-thousand kilolitres converted to cubic metres. Source rounding retained.",
            )
            for p, v in physical
        ]
        for key, product, unit, number, note in quantities:
            out.append(
                series(
                    label + "/" + key,
                    product,
                    "Japan "
                    + english[label]
                    + " "
                    + key.replace("原油", "crude")
                    .replace("製品", "products")
                    .replace("合計", "total")
                    .replace("_", " "),
                    unit,
                    "anre:stockpiling:" + label + ":" + key,
                    [
                        dict(
                            period=period,
                            value=number,
                            original_value=number if unit == "days" else number / 10000,
                            original_unit="days" if unit == "days" else "万kl",
                            conversion={}
                            if unit == "days"
                            else {
                                "factor": 10000,
                                "method": "one kilolitre equals one cubic metre; native unit is ten-thousand kilolitres",
                            },
                            native={
                                "report_text": text,
                                "reported_unit": "days" if unit == "days" else "万kl",
                            },
                        )
                    ],
                    ownership=owner,
                    definition=note,
                    inventory_measure="reported product-equivalent stocks"
                    if key == "product_equivalent"
                    else None,
                )
            )
    return out
