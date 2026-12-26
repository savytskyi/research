"""Strict parsers for official downloads; keep published product boundaries."""

import calendar
import csv
import io
import json
import math
import re
import zipfile
from datetime import datetime

BBL_M3 = 6.289810770432105
MONTHS = dict(
    zip("JAN FEV MAR ABR MAI JUN JUL AGO SET OUT NOV DEZ".split(), range(1, 13))
)


def number(value, *, signed=False):
    if value is None or str(value).strip() in (
        "",
        "..",
        "x",
        "Confidential",
        "[x]",
        "[z]",
        "[..]",
    ):
        return None
    result = float(str(value).replace(",", "."))
    if not math.isfinite(result) or (result < 0 and not signed):
        raise ValueError(f"Invalid production value: {value}")
    return result


def rate(value, period, factor=BBL_M3):
    return (
        None
        if value is None
        else value
        * factor
        / calendar.monthrange(int(period[:4]), int(period[5:7]))[1]
        / 1000
    )


def table(content, delimiter=","):
    return csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=delimiter)


class Builder:
    def __init__(self, source, country):
        self.source, self.country, self.series = source, country, {}

    def add(
        self,
        key,
        period,
        value,
        *,
        product,
        title,
        area="national",
        metric="production",
        unit="kb/d",
        original=None,
        original_unit="m3/month",
        definition="",
        aggregate=False,
        status="",
    ):
        if (
            not re.fullmatch(r"\d{4}-\d{2}", period)
            or not 1 <= int(period[5:]) <= 12
            or int(period[:4]) < 1900
        ):
            raise ValueError("Invalid monthly period")
        sid = f"{self.country}/{key}/{area}"
        s = self.series.setdefault(
            sid,
            dict(
                source=self.source,
                country=self.country,
                source_series_id=sid,
                product=product,
                metric=metric,
                title=title,
                area=area,
                unit=unit,
                definition=definition,
                points={},
            ),
        )
        if period in s["points"]:
            if not aggregate:
                raise ValueError(f"Duplicate observation: {sid}/{period}")
            old = s["points"][period]
            old["value"] = (
                None if old["value"] is None or value is None else old["value"] + value
            )
            old["original_value"] = (
                None
                if old["original_value"] is None or original is None
                else old["original_value"] + original
            )
            old["contributors"] += 1
        else:
            s["points"][period] = dict(
                period=period,
                value=value,
                original_value=original,
                original_unit=original_unit,
                status=status,
                contributors=1,
            )

    def finish(self):
        if not self.series:
            raise ValueError("No recognized observations; publication refused")
        result = list(self.series.values())
        for s in result:
            s["points"] = sorted(s["points"].values(), key=lambda p: p["period"])
        return result


def statcan(content):
    b = Builder("Statistics Canada", "CA")
    mapping = {
        "Crude oil production": ("crude", "Crude oil production"),
        "Condensate": ("condensate", "Condensate production"),
        "Pentanes plus": ("ngl", "Pentanes plus production (NGL subset)"),
        "Light and medium crude oil": ("crude", "Light and medium crude"),
        "Heavy crude oil": ("crude", "Heavy crude"),
        "Synthetic crude oil production": ("crude", "Synthetic crude"),
        "Non-upgraded production of crude bitumen": ("crude", "Non-upgraded bitumen"),
        "Exports": ("total_oil", "Crude oil and equivalent exports"),
        "Export to the United States": (
            "total_oil",
            "Crude oil and equivalent exports to the United States",
        ),
        "Export to other countries": (
            "total_oil",
            "Crude oil and equivalent exports to other countries",
        ),
    }
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        for r in table(z.read("25100063.csv")):
            flow = r["Supply and disposition"]
            if r["UOM"] != "Barrels" or flow not in mapping:
                continue
            if r["SCALAR_FACTOR"] != "units":
                raise ValueError("Unexpected Statistics Canada scalar")
            product, title = mapping[flow]
            raw = number(r["VALUE"])
            b.add(
                flow,
                r["REF_DATE"],
                rate(raw, r["REF_DATE"], 1),
                product=product,
                title=title,
                area="national" if r["GEO"] == "Canada" else r["GEO"],
                metric="exports"
                if flow
                in (
                    "Exports",
                    "Export to the United States",
                    "Export to other countries",
                )
                else "production",
                original=raw,
                original_unit="bbl/month",
                status=r["STATUS"],
                definition=(
                    "Table 25-10-0063. Crude components overlap the crude total: do not sum. Pentanes plus is a "
                    "published NGL subset. Exports combine crude and equivalent products including condensate "
                    "and pentanes plus; they are not crude-plus-condensate only."
                ),
            )
    return b.finish()


def anp(content):
    b = Builder("ANP", "BR")
    rows = list(table(content, ";"))
    periods = [
        f"{int(r['ANO']):04}-{MONTHS[r['MÊS']]:02}"
        for r in rows
        if number(r["PRODUÇÃO"]) not in (None, 0)
    ]
    if not periods:
        raise ValueError("No positive ANP reporting month; publication refused")
    last_reported = max(periods)
    seen = set()
    for r in rows:
        if r["PRODUTO"] != "PETRÓLEO" or r["LOCALIZAÇÃO"] not in ("MAR", "TERRA"):
            raise ValueError("Unexpected ANP product/location")
        period = f"{int(r['ANO']):04}-{MONTHS[r['MÊS']]:02}"
        key = (period, r["UNIDADE DA FEDERAÇÃO"], r["LOCALIZAÇÃO"])
        if key in seen:
            raise ValueError("Duplicate ANP state/location/month")
        seen.add(key)
        if period > last_reported:
            continue  # Published file pads the remaining calendar year with zeros.
        raw = number(r["PRODUÇÃO"])
        value = rate(raw, period)
        for area in (
            "national",
            r["UNIDADE DA FEDERAÇÃO"],
            "offshore" if r["LOCALIZAÇÃO"] == "MAR" else "onshore",
        ):
            b.add(
                "petroleo",
                period,
                value,
                product="crude_and_condensate",
                title="Crude oil and condensate (ANP petróleo)",
                area=area,
                original=raw,
                aggregate=True,
                definition=(
                    "ANP national petroleum metadata explicitly defines petróleo as oil and condensate, "
                    "excluding NGL (LPG and C5+). Condensate is included, not separately identified in this "
                    "state/location file. Not total liquids. Definition: "
                    "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/arquivos/ppgn-el/metadados-producao-petroleo.pdf"
                ),
            )
    return b.finish()


def sodir(content):
    b = Builder("SODIR", "NO")
    fields = {
        "prfPrdOilNetMillSm3": ("crude", "Net saleable oil"),
        "prfPrdCondensateNetMillSm3": ("condensate", "Net saleable condensate"),
        "prfPrdNGLNetMillSm3": ("ngl", "Net saleable NGL"),
    }
    seen = set()
    for r in table(content):
        period = f"{int(r['prfYear']):04}-{int(r['prfMonth']):02}"
        key = (r["prfNpdidInformationCarrier"], period)
        if key in seen:
            raise ValueError("Duplicate SODIR field/month")
        seen.add(key)
        for key, (product, title) in fields.items():
            raw = number(r[key], signed=True)
            for area in (
                "national",
                f"field:{r['prfNpdidInformationCarrier']}:{r['prfInformationCarrier']}",
            ):
                b.add(
                    key,
                    period,
                    rate(raw, period, BBL_M3 * 1e6),
                    product=product,
                    title=title,
                    area=area,
                    original=raw,
                    original_unit="million Sm3/month",
                    aggregate=area == "national",
                    definition="SODIR net saleable production; national series is the sum of reported offshore fields. Missing field returns are not zero. Oil excludes separately published condensate and NGL. Signed net-saleable adjustments are retained.",
                )
    return b.finish()


def cer(content):
    b = Builder("CER", "CA")
    for r in table(content):
        period = datetime.strptime(r["Period"], "%m/%d/%Y").strftime("%Y-%m")
        raw = number(r["Volume (bbl/d)"])
        b.add(
            "destination",
            period,
            None if raw is None else raw / 1000,
            product="crude",
            title="Crude oil exports by destination",
            area=r["PADD"],
            metric="exports",
            original=raw,
            original_unit="bbl/day",
            definition="CER export authorizations; destination is US PADD or other published destination group. Confidential volumes remain null; PADDs are not countries.",
        )
    return b.finish()


def desnz(content):
    from backend.collectors.official_production.xlsx import worksheet_rows

    rows = worksheet_rows(content, "Month")
    if len(rows) < 7 or len(rows[5]) < 10:
        raise ValueError("DESNZ workbook missing table headers")
    header = rows[5]
    if (
        "Crude oil" not in str(header[2])
        or "NGLs" not in str(header[3])
        or "thousand tonnes" not in str(rows[0][0])
        or "Exports of crude and NGLs" not in str(header[9])
    ):
        raise ValueError("DESNZ workbook schema changed")
    b = Builder("DESNZ", "GB")
    for r in rows[6:]:
        if not r:
            continue
        label = re.sub(r"\s*\[.*", "", str(r[0])).strip()
        try:
            period = datetime.strptime(label, "%B %Y").strftime("%Y-%m")
        except ValueError:
            continue
        if len(r) < 10:
            raise ValueError("Truncated DESNZ data row")
        for column, product, title, metric in (
            (2, "crude", "Crude oil", "production"),
            (
                3,
                "ngl",
                "NGLs including condensates at onshore treatment plants",
                "production",
            ),
            (9, "total_oil", "Crude and NGL exports", "exports"),
        ):
            raw = number(r[column])
            b.add(
                str(column),
                period,
                raw,
                product=product,
                title=title,
                metric=metric,
                unit="kt",
                original=raw,
                original_unit="kt/month",
                definition="Energy Trends 3.10; includes onshore and offshore. NGL includes condensates and petroleum gases derived at onshore treatment plants. Crude and NGL exports remain combined. No assumed density conversion.",
            )
    return b.finish()


def nsta(content):
    b = Builder("NSTA", "GB")
    seen = set()
    for r in json.loads(content):
        period = f"{int(r['PERIODYR']):04}-{int(r['PERIODMNTH']):02}"
        key = (r["UNITNAME"], r["UNITTYPCOD"], period)
        if key in seen:
            raise ValueError(
                "Duplicate NSTA reporting unit/period; refuse double counting"
            )
        seen.add(key)
        if r["LOCATION"] not in ("Offshore", "Onshore"):
            raise ValueError("Unexpected NSTA location")
        for col, product in (("OILPRODM3", "crude"), ("GCONDVOL", "condensate")):
            raw = number(r[col])
            for area in (
                f"field:{r['UNITNAME']}:{r['UNITTYPCOD']}",
                r["LOCATION"].lower(),
                f"region:{r['FIELDAREA']}",
            ):
                b.add(
                    col,
                    period,
                    rate(raw, period),
                    product=product,
                    title=f"NSTA reported {product}",
                    area=area,
                    original=raw,
                    aggregate=not area.startswith("field:"),
                    definition="PPRS field reporting units (not wells), oil and gas condensate separate. Regional/location sums of reported units; not an independently verified national total. Recent returns may be incomplete.",
                )
    return b.finish()


def desnz_exports(content):
    """ET 3.15 destinations only: ET 3.10 already supplies national exports."""
    from backend.collectors.official_production.xlsx import worksheet_rows

    rows = worksheet_rows(content, "Month")
    if (
        len(rows) < 6
        or [str(v or "").strip() for v in rows[4][:4]]
        != ["Year", "Month", "Destination [note 6]", "Crude and NGLs"]
        or "thousand tonnes" not in str(rows[0][0]).lower()
    ):
        raise ValueError("Unexpected ET 3.15 monthly layout")
    b = Builder("DESNZ", "GB")
    months = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
    reported = {}
    totals = {}
    for row in rows[5:]:
        if not row or row[0] is None:
            continue
        if (
            len(row) < 4
            or not isinstance(row[0], (int, float))
            or int(row[0]) != row[0]
        ):
            raise ValueError("Unexpected ET 3.15 reporting row")
        month = months.get(str(row[1]).strip().lower())
        if month is None:
            raise ValueError("Unexpected ET 3.15 month")
        period = f"{int(row[0]):04}-{month:02}"
        destination = str(row[2]).strip()
        raw = number(str(row[3])) if row[3] is not None else None
        if destination == "Total exports":
            if period in totals:
                raise ValueError("Duplicate ET 3.15 total")
            totals[period] = raw
            continue
        if not destination:
            raise ValueError("Missing ET 3.15 destination")
        reported.setdefault(period, []).append(raw)
        b.add(
            "exports_crude_ngl_destination",
            period,
            raw,
            product="total_oil",
            title="Crude and NGL exports by destination",
            area="destination:" + destination,
            metric="exports",
            unit="kt",
            original=raw,
            original_unit="kt/month",
            definition=(
                "DESNZ ET 3.15 crude and NGL exports, thousand tonnes per month. Includes condensates "
                "within primary oil; excludes refinery feedstocks and refined products. Published ultimate "
                "destination groups can include onward trade. Country list changes in 2023; Other and Other "
                "Africa are groups, not countries. National exports are collected once from ET 3.10. No "
                "assumed mass-to-barrels conversion."
            ),
        )
    if set(totals) != set(reported):
        raise ValueError("Missing ET 3.15 national check totals")
    for period, values in reported.items():
        total = totals[period]
        if (
            total is not None
            and all(v is not None for v in values)
            and abs(sum(values) - total) > 0.01 * (len(values) + 1)
        ):
            raise ValueError(f"ET 3.15 destinations do not reconcile: {period}")
    return b.finish()
