"""Read official archived workbooks, preserving cached numeric values and cell shading."""

import calendar
import hashlib
import io
import json
import math
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime
from urllib.parse import urljoin, urlparse

from backend.collectors.steo.publication import ARCHIVE
from backend.collectors.steo.units import (
    BARREL_UNITS,
    FLOW_CODE,
    VOLUME_UNITS,
    WORLD_FLOWS,
    flow_rate,
)

PARSER_VERSION = 4
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
GAS_SERIES = {
    "ngprpus",
    "ngmppus",
    "ngtcpus",
    "ngrcpus",
    "ngccpus",
    "nginx",
    "ngepcon",
    "ngexpus_lng",
    "ngexpus_pipe",
    "ngimpus_pipe",
    "ngwgpus",
    "nghhuus",
    "balit",
    "ngpsupp",
}


def discover(html, today=None):
    from bs4 import BeautifulSoup

    today = today or date.today()
    releases = {}
    # The official archive omits opening <tr> tags for several 2019 entries.
    # Repair those orphan rows before selecting dated workbook links.
    html = re.sub(r"(</tr>\s*)(?=<td\b)", r"\1<tr>", html, flags=re.I)
    for row in BeautifulSoup(html, "html.parser").select("tr"):
        edition = row.find("td")
        if edition is None:
            continue
        try:
            vintage = datetime.strptime(edition.get_text(strip=True), "%B %Y").strftime(
                "%Y-%m"
            )
        except ValueError:
            continue
        text = row.get_text(" ", strip=True)
        match = re.search(r"\b(\d{1,2}/\d{1,2}/\d{4})\b", text)
        if not match:
            continue
        released = datetime.strptime(match[1], "%m/%d/%Y").date()
        for link in row.select("a[href]"):
            url = urljoin(ARCHIVE, link["href"])
            if re.search(r"_base\.xlsx?$", url, re.I) and released <= today:
                if urlparse(url).hostname != "www.eia.gov":
                    raise ValueError("Non-EIA archive URL")
                releases[vintage] = {
                    "vintage": vintage,
                    "archive_listed_date": released.isoformat(),
                    "url": url,
                }
    if not releases:
        raise ValueError("No dated STEO workbook links found")
    return sorted(releases.values(), key=lambda x: x["vintage"])


def column_name(index):
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def xls_workbook(content, sheet_names=None):
    import xlrd

    book = xlrd.open_workbook(file_contents=content, formatting_info=True)
    result = {}
    for sheet in book.sheets():
        if sheet_names is not None and sheet.name.lower() not in sheet_names:
            continue
        rows = []
        for i in range(sheet.nrows):
            row = {}
            for j in range(sheet.ncols):
                cell = sheet.cell(i, j)
                if cell.ctype in {xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK}:
                    continue
                value = cell.value
                if isinstance(value, float):
                    value = format(value, ".15g")
                else:
                    value = str(value)
                xf = book.xf_list[cell.xf_index]
                font = book.font_list[xf.font_index]
                background = xf.background
                rgb = book.colour_map.get(background.pattern_colour_index)
                if font.italic:
                    status = "estimate_forecast"
                elif background.fill_pattern == 0 or rgb == (255, 255, 255):
                    status = "historical"
                elif (
                    background.fill_pattern == 1
                    and rgb
                    and rgb[0] == rgb[1] == rgb[2]
                    and 128 <= rgb[0] < 255
                ):
                    status = "estimate_forecast"
                else:
                    status = "unknown"
                col = column_name(j + 1)
                row[col] = (value, status, f"{col}{i + 1}")
            rows.append(row)
        result[sheet.name.lower()] = rows
    return result


def workbook(content, sheet_names=None):
    if content.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        return xls_workbook(content, sheet_names)
    z = zipfile.ZipFile(io.BytesIO(content))
    strings = []
    if "xl/sharedStrings.xml" in z.namelist():
        strings = [
            "".join(x.itertext())
            for x in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("s:si", NS)
        ]
    styles = ET.fromstring(z.read("xl/styles.xml"))
    fills = list(styles.find("s:fills", NS))
    fonts = list(styles.find("s:fonts", NS))
    xfs = list(styles.find("s:cellXfs", NS))
    rels = {
        x.get("Id"): x.get("Target")
        for x in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    }
    result = {}
    for sheet in ET.fromstring(z.read("xl/workbook.xml")).findall(
        "s:sheets/s:sheet", NS
    ):
        if sheet_names is not None and sheet.get("name").lower() not in sheet_names:
            continue
        target = rels[
            sheet.get(
                "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            )
        ]
        path = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath("xl/" + target)
        )
        rows = []
        for row in ET.fromstring(z.read(path)).findall("s:sheetData/s:row", NS):
            cells = {}
            for cell in row:
                v = cell.find("s:v", NS)
                value = (v.text or "") if v is not None else ""
                if cell.get("t") == "s":
                    value = strings[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = "".join(cell.find("s:is", NS).itertext())
                xf = xfs[int(cell.get("s", "0"))]
                fill = fills[int(xf.get("fillId", "0"))]
                italic_element = fonts[int(xf.get("fontId", "0"))].find("s:i", NS)
                italic = italic_element is not None and italic_element.get(
                    "val", "1"
                ) not in {"0", "false"}
                # EIA documents gray shading as estimates/forecasts. Accept only
                # verified white/none and gray colors; unknown shading fails closed.
                color = fill.find("s:patternFill/s:fgColor", NS)
                attrs = color.attrib if color is not None else {}
                if italic:
                    status = "estimate_forecast"
                elif not attrs or attrs == {"indexed": "9"} or attrs == {"theme": "0"}:
                    status = "historical"
                elif (
                    attrs.get("rgb", "").upper() in {"FFBFBFBF", "FFD9D9D9", "FFC0C0C0"}
                    or (attrs.get("theme") == "0" and "tint" in attrs)
                    or attrs.get("indexed") == "22"
                ):
                    status = "estimate_forecast"
                else:
                    status = "unknown"
                cells[re.sub(r"\d", "", cell.get("r"))] = (value, status, cell.get("r"))
            rows.append(cells)
        result[sheet.get("name").lower()] = rows
    return result


def footnotes(rows):
    notes = []
    active = False
    for row in rows:
        text = row.get("B", ("",))[0].strip()
        if re.match(r"^\([a-z]\)", text):
            notes.append(text)
            active = True
        elif (
            active
            and text
            and not re.match(
                r"^(Notes?:|Sources?:|Historical data:|Forecasts:|EIA completed|The approximate)",
                text,
                re.I,
            )
        ):
            notes[-1] += " " + text
        elif text:
            active = False
    return notes


def _without_barrel_units(text):
    return re.sub(
        r"\s*\(([^()]+)\)",
        lambda match: "" if match[1].lower() in BARREL_UNITS else match[0],
        text,
    ).strip()


def definition_signature(code, metadata):
    # OPEC membership changes do not change the definition of the world total.
    # Keep the underlying liquids/consumption definition, while excluding
    # unrelated organization membership footnotes from these two comparisons.
    if code in {"wtipuus", "brepuus"}:
        definition = {
            "code": code,
            "unit": metadata["unit"],
            "scope": "monthly nominal crude oil spot average",
        }
    elif code in WORLD_FLOWS:
        keyword = (
            "includes crude oil|supply includes"
            if code == "papr_world"
            else "consumption of petroleum"
        )
        relevant = [
            re.sub(r"^\([a-z]\)\s*", "", note)
            for note in metadata["notes"]
            if re.search(keyword, note, re.I)
        ]
        definition = {
            "code": code,
            "unit": "mb/d",
            "notes": relevant,
            "scope": "world petroleum and other liquids",
        }
        if not relevant:
            # Without scope footnotes, preserve the section, row and table
            # identity while ignoring reviewed unit spellings.
            definition["unverified_notes"] = {
                "table": metadata.get("table"),
                "context": _without_barrel_units(
                    metadata.get("section_context", metadata.get("context", ""))
                ),
                "label": _without_barrel_units(metadata.get("label", "")),
                "notes": metadata["notes"],
            }
    else:
        definition = metadata
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[
        :16
    ]


def parse_legacy_analysis(sheets, content, release):
    """Early archive files contain US analysis sheets, not world tables."""
    result, metadata = {}, {}
    selected = {
        "wtipuus",
        "brepuus",
        "coprpus",
        "patcpusx",
        "cosxpus",
        "cosqpus",
        "mgtspus",
        "dfpspus",
        "jfpspus",
        "rfpspus",
        "ottspus",
        "pasxpus",
    }
    for name in [
        "petroleum",
        "petroleum us",
        "all prices",
        " prices us",
        "prices us",
        "natural gas",
        "natural gas us",
    ]:
        rows = sheets.get(name, [])
        periods = {}
        for row in rows:
            if row.get("A", ("",))[0].strip().lower() == "datex":
                for col, cell in row.items():
                    if re.fullmatch(r"(19|20)\d{4}", cell[0]):
                        datetime.strptime(cell[0], "%Y%m")
                        periods[col] = cell[0][:4] + "-" + cell[0][4:]
                break
        for row in rows:
            code = row.get("A", ("",))[0].strip().lower()
            if code not in selected | GAS_SERIES:
                continue
            label = row.get("B", ("",))[0].strip()
            if re.search(r"\(MMBD\)", label, re.I):
                unit = "mb/d"
            elif re.search(r"\(MMB\)", label, re.I):
                unit = "million bbl"
            elif re.search(r"\(\$/Bbl\)", label, re.I):
                unit = "USD/bbl"
            elif code in GAS_SERIES and "(BCFD)" in label.upper():
                unit = "Bcf/d"
            elif code in GAS_SERIES and "(BCF)" in label.upper():
                unit = "Bcf"
            elif code in GAS_SERIES:
                continue  # Historical workbook layouts and units vary.
            else:
                raise ValueError(f"Unverified legacy units: {code}: {label}")
            meta = {
                "label": label,
                "unit": unit,
                "table": name,
                "context": "United States · legacy analysis workbook",
                "notes": [],
            }
            values = []
            for col, period in periods.items():
                raw, status, cell = row.get(col, ("", "unknown", ""))
                if not raw.strip() or raw.strip().lower() in {
                    "na",
                    "n/a",
                    "#n/a",
                    "-",
                    "--",
                }:
                    continue
                value = float(raw)
                if not math.isfinite(value):
                    raise ValueError("Nonfinite legacy STEO value")
                if period >= release["vintage"]:
                    status = "estimate_forecast"
                if status == "unknown":
                    raise ValueError(f"Unrecognized legacy formatting: {name}!{cell}")
                values.append(
                    {"period": period, "value": value, "status": status, "cell": cell}
                )
            if values and code not in result:
                result[code] = values
                metadata[code] = {
                    **meta,
                    "definition": definition_signature(code, meta),
                }
    if "wtipuus" not in result:
        raise ValueError("Unsupported early STEO analysis workbook")
    return {
        **release,
        "parser_version": PARSER_VERSION,
        "source_id": "eia_steo",
        "frequency": "monthly",
        "sha256": hashlib.sha256(content).hexdigest(),
        "series": metadata,
        "values": result,
        "coverage_notes": [
            "This official archived workbook contains US analysis sheets. Global supply, demand and balances are unavailable in this workbook; PDF tables have not been extracted."
        ],
    }


def parse_release(content, release):
    sheets = workbook(
        content,
        {
            "dates",
            "2tab",
            "3atab",
            "3btab",
            "3ctab",
            "3dtab",
            "3etab",
            "5atab",
            "natural gas",
            "natural gas us",
            "petroleum",
            "petroleum us",
            "all prices",
            " prices us",
            "prices us",
        },
    )
    if "2tab" not in sheets and any(
        name in sheets for name in ["petroleum", "petroleum us"]
    ):
        return parse_legacy_analysis(sheets, content, release)
    published_months = set()
    for rows in [sheets.get("dates", []), sheets.get("2tab", [])]:
        for row in rows[:4]:
            for value, _, _ in row.values():
                match = re.search(
                    r"\b("
                    + "|".join(calendar.month_name[1:])
                    + r")\s+(20\d{2}|19\d{2})\b",
                    value,
                )
                if match:
                    published_months.add(
                        f"{match[2]}-{list(calendar.month_name).index(match[1]):02d}"
                    )
    if release.get("vintage") and published_months != {release["vintage"]}:
        raise ValueError(
            f"Workbook release month mismatch: expected {release['vintage']}, found {sorted(published_months)}"
        )
    result = {}
    metadata = {}
    classification_warnings = []
    for name in ["2tab", "3atab", "3btab", "3ctab", "3dtab", "3etab", "5atab"]:
        rows = sheets.get(name, [])
        if not rows:
            continue
        title = next(
            (r["B"][0] for r in rows if "B" in r and r["B"][0].startswith("Table ")), ""
        )
        notes = footnotes(rows)
        years, periods = {}, {}
        for r in rows:
            for col, (value, _, _) in r.items():
                if col in {"A", "B"}:
                    continue
                if re.fullmatch(r"20\d{2}|19\d{2}", value):
                    years[col] = int(value)
            if len(years) and any(c[0] == "Jan" for c in r.values()):
                year = None
                for col, (value, _, _) in r.items():
                    if col in years:
                        year = years[col]
                    if value in list(calendar.month_abbr)[1:] and year:
                        periods[col] = (
                            f"{year}-{list(calendar.month_abbr).index(value):02d}"
                        )
                break
        unit_context = title
        for r in rows:
            code = r.get("A", ("", "", ""))[0].strip().lower()
            label = r.get("B", ("", "", ""))[0].strip()
            declarations = re.findall(r"\(([^()]+)\)", label.lower())
            barrel_unit = next(
                (BARREL_UNITS[u] for u in declarations if u in BARREL_UNITS), None
            )
            has_units = barrel_unit or any(
                phrase in label.lower()
                for phrase in ("dollars per barrel", "billion cubic feet")
            )
            section = re.match(
                r"(?:production|consumption|demand|supply|inventory|end.of.period)\b",
                label,
                re.I,
            )
            if not code and (has_units or section and declarations):
                unit_context = label
            row_context = label if has_units else unit_context
            if name == "2tab" and code not in {"brepuus", "wtipuus", "nghhuus"}:
                continue
            if name == "5atab" and code not in GAS_SERIES:
                continue
            if not re.fullmatch(r"[a-z][a-z0-9_]+", code) or not periods:
                continue
            if code == "nghhuus":
                if "dollars per million btu" not in label.lower():
                    continue
                unit = "USD/MMBtu"
            elif "billion cubic feet per day" in row_context.lower():
                unit = "Bcf/d"
            elif "billion cubic feet" in row_context.lower():
                unit = "Bcf"
            elif "dollars per barrel" in row_context.lower():
                unit = "USD/bbl"
            else:
                unit = next(
                    (
                        BARREL_UNITS[u]
                        for u in re.findall(r"\(([^()]+)\)", row_context.lower())
                        if u in BARREL_UNITS
                    ),
                    None,
                )
                if (
                    FLOW_CODE.match(code)
                    and not has_units
                    and any(
                        re.search(
                            r"barrels?|/|per (?:day|month|year)|units?|gallons?|tonnes?|percent|index",
                            u,
                        )
                        or (
                            code in WORLD_FLOWS
                            and not re.fullmatch(r"[a-z](?:\s*,\s*[a-z])*", u)
                        )
                        for u in declarations
                    )
                ):
                    unit = None  # Explicit, unsupported row units cannot inherit the section unit.
                if unit is None and not FLOW_CODE.match(code):
                    if code in GAS_SERIES:
                        continue
                    raise ValueError(f"Unverified units: {name} {code}")
            definition = {
                "label": label,
                "unit": unit,
                "table": name,
                "context": row_context,
                "notes": notes,
            }
            if unit in VOLUME_UNITS or unit == "bbl":
                if (
                    FLOW_CODE.match(code)
                    and (
                        barrel_unit
                        or re.search(
                            r"production|consumption|demand|supply|withdrawals",
                            row_context,
                            re.I,
                        )
                    )
                    and not re.search(
                        r"end.of.period|stocks|inventories", row_context, re.I
                    )
                ):
                    definition["frequency"] = (
                        "monthly"  # Volume flow in a workbook month column.
                    )
            signature = definition_signature(
                code,
                {**definition, "section_context": unit_context}
                if code in WORLD_FLOWS
                else definition,
            )
            values = []
            for col, period in periods.items():
                if col not in r:
                    continue
                raw, status, cell = r[col]
                try:
                    value = float(raw)
                except ValueError:
                    if raw.strip().lower() not in {
                        "",
                        "-",
                        "--",
                        "na",
                        "n/a",
                        "#n/a",
                        "(s)",
                        "(na)",
                    }:
                        raise ValueError(f"Invalid numeric value: {name}!{cell}: {raw}")
                    continue
                if not math.isfinite(value):
                    raise ValueError("Nonfinite STEO value")
                if status == "unknown":
                    raise ValueError(
                        f"Unrecognized historical/forecast shading: {name}!{cell}"
                    )
                if (
                    release.get("vintage")
                    and period >= release["vintage"]
                    and status == "historical"
                ):
                    classification_warnings.append(
                        {
                            "series": code,
                            "period": period,
                            "cell": f"{name}!{cell}",
                            "source_format": status,
                            "reason": "Target month is not complete at publication; cannot be a reported monthly observation",
                        }
                    )
                    status = "estimate_forecast"
                if code == "nghhuus" and status == "historical":
                    continue  # The workbook credits Refinitiv for historical spot prices.
                values.append(
                    {"period": period, "value": value, "status": status, "cell": cell}
                )
            if not values:
                continue
            # Duplicate table rows must agree; prefer the first canonical table.
            if code in result:
                old = {x["period"]: x["value"] for x in result[code]}
                overlap = [x for x in values if x["period"] in old]
                if FLOW_CODE.match(code):
                    try:
                        differences = [
                            flow_rate(old[x["period"]], metadata[code], x["period"])
                            - flow_rate(x["value"], definition, x["period"])
                            for x in overlap
                        ]
                    except (ValueError, TypeError):
                        # Keep the canonical row and let preparation validate it.
                        continue
                else:
                    if overlap and metadata[code]["unit"] != unit:
                        raise ValueError(f"Conflicting duplicate units for {code}")
                    differences = [old[x["period"]] - x["value"] for x in overlap]
                if any(abs(delta) > 1e-6 for delta in differences):
                    raise ValueError(f"Conflicting duplicate series {code}")
                continue
            result[code] = values
            metadata[code] = {**definition, "definition": signature}
    # Older workbook definitions are deliberately rejected instead of guessed.
    if not {"papr_world", "patc_world", "wtipuus"} <= result.keys():
        raise ValueError(
            "Unsupported workbook series schema; core verified series missing"
        )
    return {
        **release,
        "parser_version": PARSER_VERSION,
        "source_id": "eia_steo",
        "frequency": "monthly",
        "sha256": hashlib.sha256(content).hexdigest(),
        "series": metadata,
        "values": result,
        "classification_warnings": classification_warnings,
    }
