"""Read official EI XLSX tables without resampling or evaluating formulas.

Keep country definitions, sheet names, units, source flags and notes. Header
annotations (growth rates/shares) are never mistaken for annual observations.
"""

from collections import Counter
from io import BytesIO
import math
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from backend.markets.energy.countries import country
from backend.markets.energy.units import (
    EI_UNITS as UNITS,
    normalized_ei_unit as normalized_unit,
)

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
ALIASES = {
    "US": "US",
    "Republic of Korea": "KR",
    "South Korea": "KR",
    "Turkiye": "TR",
    "Türkiye": "TR",
    "Turkey": "TR",
    "Viet Nam": "VN",
    "Vietnam": "VN",
    "China Hong Kong SAR": "HK",
    "United Kingdom": "GB",
    "Netherlands": "NL",
    "Venezuela": "VE",
    "Trinidad & Tobago": "TT",
    "Czech Republic": "CZ",
    "Brunei": "BN",
    "Syria": "SY",
    "Bolivia": "BO",
    "UAE": "AE",
    "Republic of Congo": "CG",
    "Curacao": "CW",
    "The Dominican Republic": "DO",
}
AGGREGATES = {
    "Netherlands Antilles",
    "OPEC",
    "Non-OPEC",
    "Canadian Oil Sands: Total",
    "Venezuela: Orinoco Belt",
    "USSR",
    "Former Soviet Union",
    "OECD",
    "Non-OECD",
    "European Union",
    "Central America",
    "Eastern Africa",
    "Middle Africa",
    "Western Africa",
    "Europe",
    "CIS",
    "Middle East",
    "Africa",
    "Asia Pacific",
    "Rest of World",
    "Behind-the-meter",
    "Front-of-the-meter",
    "Blue",
    "Green",
}


def sheet_metric(name):
    n = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    # Multi-dimensional snapshots cannot be treated as annual country histories.
    if any(
        word in n for word in ("regional", "by source", "by fuel", "technology types")
    ):
        return None
    if re.search(r"\b(per capita|shares?|prices?|growth|ratio)\b", n):
        return None
    if n in ("co2 from energy", "co2 from flaring"):
        return ("energy", "co2", "emissions")
    if n in ("co2 process emissions methane", "co2e emissions"):
        return ("energy", "co2e", "emissions")
    if n == "ccus capture capacity":
        return ("energy", "co2", "capacity")
    if n == "natural gas flaring":
        return ("gas", "natural_gas", "flaring")
    if n == "gas h2 production capacity":
        return ("energy", "hydrogen", "capacity")
    if n == "grid scale bess capacity":
        return ("electricity", "battery_storage", "capacity")
    if n == "data centre demand":
        return ("electricity", "data_centres", "consumption")
    if n.startswith("oil proved reserves history"):
        return ("oil", "total_oil", "reserves")
    if n.startswith("gas proved reserves history"):
        return ("gas", "natural_gas", "reserves")
    if n == "gas lng imports bcm":
        return ("lng", "lng", "imports")
    if n == "gas lng exports bcm":
        return ("lng", "lng", "exports")
    if "trade" in n or "reserves" in n:
        return None
    for prefix, product in [
        ("oil inputs", "total_oil"),
        ("gas inputs", "natural_gas"),
        ("coal inputs", "coal"),
        ("other inputs", "other_generation"),
    ]:
        if n.startswith(prefix) and "elec generation" in n:
            return ("electricity", product, "generation")
    if re.fullmatch(r"crude cond production barrels", n):
        return ("oil", "crude_and_condensate", "production")
    if re.fullmatch(r"ngls production barrels", n):
        return ("oil", "ngl", "production")
    if n == "liquids consumption barrels":
        return ("oil", "total_liquids", "consumption")
    if n.startswith("oil refinery") or n.startswith("oil refining"):
        if "capacit" in n:
            return ("oil", "total_oil", "capacity")
        if "throughput" in n:
            return ("oil", "total_oil", "throughput")
    for prefix, commodity, product in [
        ("oil", "oil", "total_oil"),
        ("gas", "gas", "natural_gas"),
        ("natural gas", "gas", "natural_gas"),
        ("coal", "coal", "coal"),
    ]:
        match = re.fullmatch(
            rf"{prefix} (production|consumption) (?:barrels|tonnes|mt|bcm|bcf|ej)", n
        )
        if match:
            return (commodity, product, match[1])
    if n.startswith("primary energy") and re.search(r"\bcons(?:umption)?\b", n):
        return ("energy", "all_energy", "consumption")
    if n.startswith("total energy supply"):
        return ("energy", "all_energy", "supply")
    if n.startswith("electricity generation"):
        return ("electricity", "electricity", "generation")
    if n.startswith("geo biomass other"):
        return (
            "electricity" if n.endswith("twh") else "energy",
            "other_renewables",
            "generation" if n.endswith("twh") else "consumption",
        )
    if n.startswith("solar behind the meter"):
        return ("electricity", "solar_behind_meter", "capacity")
    for prefix, product in [
        ("renewable", "renewables"),
        ("ren power", "renewables"),
        ("hydro", "hydro"),
        ("nuclear", "nuclear"),
        ("solar", "solar"),
        ("wind", "wind"),
        ("geothermal", "geothermal"),
        ("biofuel", "biofuels"),
    ]:
        if not n.startswith(prefix):
            continue
        # Meaning comes from the source definition, never merely from the unit.
        metric = (
            "capacity"
            if "capacit" in n
            else "consumption"
            if re.search(r"\bcons(?:umption)?\b", n)
            else "production"
            if "production" in n
            else "generation"
            if re.search(r"\b(generation|power)\b", n)
            else None
        )
        if metric:
            return (
                "energy" if metric in ("consumption", "production") else "electricity",
                product,
                metric,
            )
    # Legacy sheet labels retained for older official editions.
    if n in ("oil refinery capacities", "oil refinery throughput"):
        return ("oil", "total_oil", "capacity" if "capacities" in n else "throughput")
    return None


def sheets(content, *, all_sheets=False):
    with ZipFile(BytesIO(content)) as z:
        if sum(i.file_size for i in z.infolist()) > 300_000_000:
            raise ValueError("Workbook exceeds uncompressed size limit")
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            strings = [
                "".join(t.text or "" for t in si.findall(".//m:t", NS))
                for si in ET.fromstring(z.read("xl/sharedStrings.xml"))
            ]
        relationships = {
            r.attrib["Id"]: r.attrib["Target"]
            for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        }
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).findall(
            "m:sheets/m:sheet", NS
        ):
            name = sheet.attrib["name"]
            if not all_sheets and not sheet_metric(name):
                continue
            target = relationships[sheet.attrib[REL]]
            path = (
                target.lstrip("/")
                if target.startswith("/")
                else posixpath.normpath("xl/" + target)
            )
            rows = []
            for row in ET.fromstring(z.read(path)).findall("m:sheetData/m:row", NS):
                cells = {}
                for c in row.findall("m:c", NS):
                    letters = re.match("[A-Z]+", c.attrib["r"])[0]
                    col = 0
                    for char in letters:
                        col = col * 26 + ord(char) - 64
                    v = c.find("m:v", NS)
                    value = v.text if v is not None else None
                    kind = c.attrib.get("t")
                    if kind == "s" and value is not None:
                        value = strings[int(value)]
                    elif kind == "inlineStr":
                        value = "".join(t.text or "" for t in c.findall(".//m:t", NS))
                    elif kind not in ("str", "e") and value is not None:
                        value = float(value)
                    cells[col - 1] = value
                rows.append(cells)
            yield name, rows


def annual_header(rows, name):
    for index, row in enumerate(rows[:20]):
        numeric_years = {
            c: int(v)
            for c, v in row.items()
            if isinstance(v, (int, float))
            and math.isfinite(v)
            and float(v).is_integer()
            and 1900 <= v <= 2100
        }
        if len(numeric_years) < 3:
            continue
        annotations = [
            c
            for r in rows[: index + 1]
            for c, v in r.items()
            if isinstance(v, str) and re.search(r"\b(growth|share|change)\b", v, re.I)
        ]
        cutoff = min(
            (c for c in annotations if c > min(numeric_years)), default=math.inf
        )
        years = {c: y for c, y in numeric_years.items() if c < cutoff}
        if len(years) < 3 or list(years.values()) != sorted(set(years.values())):
            raise ValueError(f"Invalid or duplicate annual header in {name}")
        return index, years
    raise ValueError(f"No annual header in recognized sheet: {name}")


def numeric(raw, *, signed=False):
    if raw is None:
        return None
    text = str(raw).strip()
    if text.lower() in (
        "",
        "-",
        "–",
        "—",
        "..",
        "...",
        "n/a",
        "na",
        "#n/a",
        "†",
        "*",
        "^",
        "♦",
        "w",
    ):
        return None
    value = float(text)
    if not math.isfinite(value) or (value < 0 and not signed):
        raise ValueError(f"Invalid non-negative annual value: {raw}")
    return value


def geography(label):
    cleaned = label.strip().rstrip("*#†").strip()
    if cleaned in AGGREGATES or re.match(
        r"^(Total\b|Other\b|Rest of\b|of which:)", cleaned, re.I
    ):
        return None
    return country(ALIASES.get(cleaned, cleaned))["iso2"]


def parse(content, source_url, *, primary_only=False):
    result, excluded, unmapped = [], Counter(), Counter()
    edition = None
    definitions = []
    names = []
    for name, rows in sheets(content, all_sheets=True):
        names.append(name)
        if name == "Contents":
            editions = {
                int(m.group(1))
                for row in rows
                for value in row.values()
                if isinstance(value, str)
                for m in re.finditer(
                    r"\b(20\d{2}) (?:Energy Institute|EI) Statistical Review", value
                )
            }
            if len(editions) > 1:
                raise ValueError("Ambiguous EI workbook edition")
            edition = next(iter(editions), None)
        if name.strip() == "Definitions":
            definitions = [
                v.strip()
                for row in rows
                for v in row.values()
                if isinstance(v, str) and v.strip() and v.strip() != "Contents"
            ]
        classification = sheet_metric(name)
        if not classification:
            continue
        if primary_only and classification != ("energy", "all_energy", "consumption"):
            continue
        index, years = annual_header(rows, name)
        unit_candidates = [
            v.strip()
            for row in rows[: index + 1]
            for v in row.values()
            if isinstance(v, str) and normalized_unit(v) in UNITS
        ]
        if not unit_candidates:
            raise ValueError(f"Unrecognized source unit in {name}")
        original_unit = unit_candidates[-1]
        unit = UNITS[normalized_unit(original_unit)]
        commodity, product, metric = classification
        last_data = max(
            (
                i
                for i, row in enumerate(rows)
                if i > index and any(row.get(c) is not None for c in years)
            ),
            default=index,
        )
        notes = [
            v.strip()
            for row in rows[last_data + 1 :]
            for c, v in row.items()
            if c < min(years) and isinstance(v, str) and v.strip()
        ]
        title = next(
            (
                row.get(0).strip()
                for row in rows[:index]
                if isinstance(row.get(0), str) and row[0].strip()
            ),
            name,
        )
        seen = set()
        for row in rows[index + 1 : last_data + 1]:
            # Country totals precede a separate regional/fuel breakdown.
            if isinstance(row.get(0), str) and re.search(
                r"Biofuels (production|consumption) by fuel type", row[0], re.I
            ):
                break
            label = next(
                (
                    v.strip()
                    for c, v in sorted(row.items())
                    if c < min(years) and isinstance(v, str) and v.strip()
                ),
                None,
            )
            if not label or not any(row.get(c) is not None for c in years):
                continue
            try:
                code = geography(label)
            except ValueError:
                unmapped[label] += 1
                continue
            if code is None:
                excluded[label] += 1
                continue
            if code in seen:
                raise ValueError(f"Duplicate country in {name}: {label}")
            seen.add(code)
            points = [
                {
                    "period": str(year),
                    "value": numeric(row.get(c), signed=product == "other_generation"),
                    "raw_value": row.get(c),
                }
                for c, year in years.items()
            ]
            if not any(p["value"] is not None for p in points):
                continue
            result.append(
                dict(
                    source_series_id=name,
                    title=name,
                    source_title=title,
                    country=code,
                    commodity=commodity,
                    product=product,
                    metric=metric,
                    unit=unit,
                    original_unit=original_unit,
                    source_country=label,
                    source_url=source_url,
                    notes=notes,
                    points=points,
                )
            )
    if unmapped:
        raise ValueError(
            f"Unmapped EI country/row labels; add reviewed mappings: {dict(unmapped)}"
        )
    if not result:
        raise ValueError("No supported country histories in workbook")
    required = {
        ("oil", "production"),
        ("oil", "consumption"),
        ("oil", "capacity"),
        ("oil", "throughput"),
        ("gas", "production"),
        ("gas", "consumption"),
        ("coal", "consumption"),
        ("electricity", "generation"),
    }
    missing = (
        set()
        if primary_only
        else required - {(r["commodity"], r["metric"]) for r in result}
    )
    if missing:
        raise ValueError(f"Incomplete workbook; missing core series: {sorted(missing)}")
    if primary_only:
        if edition != 2024:
            raise ValueError(
                "Historical primary energy import requires the reviewed 2024 edition"
            )
        if any(
            r["unit"] != "EJ" or any(int(p["period"]) > 2023 for p in r["points"])
            for r in result
        ):
            raise ValueError("Unexpected units or years in 2024 primary energy archive")
    return dict(
        schema_version=1,
        source="Energy Institute",
        source_url=source_url,
        edition=edition,
        series=result,
        historical_primary=primary_only,
        excluded_geographies=dict(excluded),
        definitions=definitions,
        imported_sheets=sorted({r["source_series_id"] for r in result}),
        excluded_sheets=[n for n in names if not sheet_metric(n)],
    )
