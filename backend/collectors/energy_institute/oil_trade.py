"""EI annual oil trade between trade areas, kept apart from country histories.

Three sheets of the all-data workbook describe inter-area oil trade (FGE NexantECA
data). An area is either one country published as its own area (US, China, ...) or
a region; intra-area movements are excluded by the source. Published areas are
retained as published: country flows are never derived from regional totals, and
these annual area figures are not mixed with monthly customs/country trade.
"""

import json
import math
import re

from backend.collectors.energy_institute.workbook import (
    UNITS,
    annual_header,
    normalized_unit,
    numeric,
    sheets,
)

MOVEMENTS = re.compile(r"^Oil trade movements$")
AREA_TRADE = re.compile(r"^Oil - Trade movements in \d{2}-\d{2}$")
INTER_AREA = re.compile(r"^Oil - Inter-area movements$")

# Reviewed trade-area vocabulary: label -> (id, kind, ISO2 when the area is one country).
# kind: country (one country is the whole area), region, residual (complement of the
# areas listed beside it in the same table and flow), world.
AREAS = {
    "US": ("us", "country", "US"),
    "Canada": ("canada", "country", "CA"),
    "Mexico": ("mexico", "country", "MX"),
    "China": ("china", "country", "CN"),
    "India": ("india", "country", "IN"),
    "Japan": ("japan", "country", "JP"),
    "Russia": ("russia", "country", "RU"),
    "Saudi Arabia": ("saudi_arabia", "country", "SA"),
    "Iraq": ("iraq", "country", "IQ"),
    "Kuwait": ("kuwait", "country", "KW"),
    "United Arab Emirates": ("uae", "country", "AE"),
    "UAE": ("uae", "country", "AE"),
    "Singapore": ("singapore", "country", "SG"),
    "Europe": ("europe", "region", None),
    "S. & Cent. America": ("south_central_america", "region", None),
    "Middle East": ("middle_east", "region", None),
    "Middle East (ex Saudi Arabia)": ("middle_east_ex_saudi_arabia", "region", None),
    "Africa": ("africa", "region", None),
    "North Africa": ("north_africa", "region", None),
    "West Africa": ("west_africa", "region", None),
    "East & S. Africa": ("east_southern_africa", "region", None),
    "Australasia": ("australasia", "region", None),
    "Asia Pacific (ex Japan)": ("asia_pacific_ex_japan", "region", None),
    "Other CIS": ("other_cis", "residual", None),
    "Other Middle East": ("other_middle_east", "residual", None),
    "Other Asia Pacific": ("other_asia_pacific", "residual", None),
    "Rest of World": ("rest_of_world", "residual", None),
    "Total World": ("world", "world", None),
}
PRODUCTS = {
    "crude_and_products": "Crude oil (including condensates) plus refined products; excludes biofuels. "
    "Crude plus product in Oil - Trade movements equals these totals.",
    "crude_and_condensate": "Crude oil including condensates.",
    "refined_products": "Refined oil products; excludes biofuels.",
}
SECTION_PRODUCT = {"crude": "crude_and_condensate", "product": "refined_products"}
COMMON_NOTES = (
    "Bunker fuel use is not included as exports. Intra-area movements "
    "(for example, between countries within Europe) are excluded."
)


def area(label, footnotes=None):
    """Return (area id, footnote) for a reviewed label; trailing footnote digits are documented notes."""
    text = label.strip()
    footnote = None
    match = re.fullmatch(r"(.*?\D)(\d)", text)
    if match and footnotes and match[2] in footnotes:
        text, footnote = match[1].strip(), footnotes[match[2]]
    if text not in AREAS:
        raise ValueError(
            f"Unmapped EI oil trade area; add a reviewed mapping: {label!r}"
        )
    return AREAS[text][0], footnote


def table_end(rows, start):
    """First source/notes row: cells below it (e.g. a stray working value) are not data."""
    return next(
        (
            i
            for i, row in enumerate(rows)
            if i > start
            and isinstance(row.get(0), str)
            and re.match(r"^(Source|Notes?)\b", row[0].strip())
        ),
        len(rows),
    )


def notes_after(rows, start):
    return [
        v.strip()
        for row in rows[start:]
        for c, v in sorted(row.items())
        if c == 0 and isinstance(v, str) and v.strip()
    ]


def value(raw):
    # Published magnitudes are non-negative; "n/a" and blanks stay null (never zero).
    return numeric(raw)


def close(a, b):
    return (
        a is not None
        and b is not None
        and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
    )


def parse_movements(name, rows):
    index, years = annual_header(rows, name)
    unit_label = rows[index].get(0)
    if (
        not isinstance(unit_label, str)
        or UNITS.get(normalized_unit(unit_label)) != "kb/d"
    ):
        raise ValueError(f"Unexpected unit in {name}: {unit_label!r}")
    end = table_end(rows, index)
    notes = notes_after(rows, end)
    footnotes = {
        m[1]: m[2].strip() for n in notes for m in [re.match(r"^(\d)\s+(.*)$", n)] if m
    }
    title = rows[0].get(0, name).strip()
    records, flow, seen = [], None, set()
    for row in rows[index + 1 : end]:
        label = row.get(0)
        if not isinstance(label, str) or not label.strip():
            continue
        if label.strip() in ("Imports", "Exports") and not any(
            row.get(c) is not None for c in years
        ):
            flow = label.strip().lower()
            continue
        if flow is None:
            raise ValueError(f"{name}: row before Imports/Exports section: {label!r}")
        area_id, footnote = area(label, footnotes)
        if (flow, area_id) in seen:
            raise ValueError(f"Duplicate area in {name}: {flow} {label}")
        seen.add((flow, area_id))
        for c, year in years.items():
            records.append(
                dict(
                    dataset="movements",
                    flow=flow,
                    area=area_id,
                    year=year,
                    product="crude_and_products",
                    unit="kb/d",
                    value=value(row.get(c)),
                    raw_value=row.get(c),
                    source_label=label.strip(),
                    **({"footnote": footnote} if footnote else {}),
                )
            )
    if {f for f, _ in seen} != {"imports", "exports"}:
        raise ValueError(f"{name}: missing Imports or Exports section")
    for flow in ("imports", "exports"):
        if (flow, "world") not in seen:
            raise ValueError(f"{name}: missing Total World {flow}")
    meta = dict(
        sheet=name,
        title=title,
        unit="kb/d",
        original_unit=unit_label.strip(),
        first_year=min(years.values()),
        last_year=max(years.values()),
        product="crude_and_products",
        notes=notes,
        relationship="Annual imports into, or exports from, each listed trade area; not bilateral.",
    )
    return meta, records


def parse_area_trade(name, rows):
    year_cells = sorted(
        (c, int(v))
        for c, v in rows[1].items()
        if isinstance(v, float) and 1900 <= v <= 2100
    )
    columns = sorted(
        c
        for c, v in rows[2].items()
        if isinstance(v, str) and v.strip().lower() in SECTION_PRODUCT
    )
    flows = {c: str(rows[3].get(c, "")).strip().lower() for c in columns}
    if not columns or any(f not in ("imports", "exports") for f in flows.values()):
        raise ValueError(f"{name}: unexpected crude/product import/export header")
    # Each year is a merged block of Imports then Exports; a block restarts at Imports.
    blocks = [[columns[0]]]
    for previous, c in zip(columns, columns[1:]):
        if flows[c] == "imports" and flows[previous] == "exports":
            blocks.append([])
        blocks[-1].append(c)
    if len(blocks) != len(year_cells) or any(
        not block[0] <= c <= block[-1] for block, (c, _) in zip(blocks, year_cells)
    ):
        raise ValueError(f"{name}: year headers do not align with crude/product blocks")
    column_meta = {
        c: (year, SECTION_PRODUCT[rows[2][c].strip().lower()], flows[c])
        for block, (_, year) in zip(blocks, year_cells)
        for c in block
    }
    if len(set(column_meta.values())) != len(column_meta):
        raise ValueError(f"{name}: duplicate column definitions")
    records, unit, original_unit, seen = [], None, None, set()
    end = table_end(rows, 3)
    for row in rows[3:end]:
        label = row.get(0)
        if not isinstance(label, str) or not label.strip():
            continue
        if normalized_unit(label) in UNITS:
            original_unit, unit = label.strip(), UNITS[normalized_unit(label)]
            if unit not in ("Mt", "kb/d"):
                raise ValueError(f"{name}: unexpected unit {label!r}")
            if not any(
                row.get(c) is not None and not isinstance(row.get(c), str)
                for c in column_meta
            ):
                continue
        if not any(isinstance(row.get(c), (int, float)) for c in column_meta):
            if unit and label.strip() in AREAS:
                raise ValueError(f"{name}: empty area row {label!r}")
            continue
        if unit is None:
            raise ValueError(f"{name}: data before unit header")
        area_id, _ = area(label)
        if (unit, area_id) in seen:
            raise ValueError(f"Duplicate area in {name}: {label} {unit}")
        seen.add((unit, area_id))
        for c, (year, product, flow) in column_meta.items():
            records.append(
                dict(
                    dataset="area_trade",
                    flow=flow,
                    area=area_id,
                    year=year,
                    product=product,
                    unit=unit,
                    value=value(row.get(c)),
                    raw_value=row.get(c),
                    source_label=label.strip(),
                    original_unit=original_unit,
                )
            )
    if {u for u, _ in seen} != {"Mt", "kb/d"} or {a for u, a in seen if u == "Mt"} != {
        a for u, a in seen if u == "kb/d"
    }:
        raise ValueError(
            f"{name}: million tonnes and barrels daily sections must list the same areas"
        )
    meta = dict(
        sheet=name,
        title=rows[0].get(0, name).strip(),
        units=["Mt", "kb/d"],
        years=[y for _, y in year_cells],
        products=["crude_and_condensate", "refined_products"],
        notes=notes_after(rows, end),
        relationship="Annual imports into, or exports from, each listed trade area, split crude/product; not bilateral.",
    )
    return meta, records


def parse_inter_area(name, rows, year):
    if year is None:
        raise ValueError(f"{name}: Contents does not state the table year")
    title = rows[0].get(0, name).strip()
    header = next(
        i
        for i, row in enumerate(rows)
        if isinstance(row.get(0), str) and re.match(r"^Crude \(", row[0])
    )
    destinations = {
        c: v.strip()
        for c, v in rows[header].items()
        if c > 0 and isinstance(v, str) and v.strip()
    }
    total_column = next((c for c, v in destinations.items() if v == "Total"), None)
    if total_column is None:
        raise ValueError(f"{name}: missing Total column")
    destination_ids = {
        c: area(v)[0] for c, v in destinations.items() if c != total_column
    }
    records, totals, product, original_unit, seen = [], {}, None, None, set()
    end = table_end(rows, header)
    for row in rows[header:end]:
        label = row.get(0)
        if not isinstance(label, str) or not label.strip():
            continue
        section = re.match(r"^(Crude|Product) \((.+)\)$", label.strip())
        if section:
            product, original_unit = SECTION_PRODUCT[section[1].lower()], section[2]
            if UNITS.get(normalized_unit(original_unit)) != "Mt":
                raise ValueError(f"{name}: unexpected unit {label!r}")
            continue
        if label.strip() == "From":
            continue
        if not any(isinstance(row.get(c), (int, float)) for c in destinations):
            continue
        if product is None:
            raise ValueError(f"{name}: data before crude/product section")
        if label.strip() == "Total imports":
            totals[(product, "imports")] = {
                destination_ids.get(c, "total"): value(row.get(c)) for c in destinations
            }
            continue
        origin, _ = area(label)
        if (product, origin) in seen:
            raise ValueError(f"Duplicate origin in {name}: {label}")
        seen.add((product, origin))
        flows = {}
        for c, destination in destination_ids.items():
            flows[destination] = value(row.get(c))
            # Same-area cells print 0 because intra-area trade is excluded, not because none occurred.
            intra = destination == origin
            if intra and flows[destination]:
                raise ValueError(f"{name}: non-zero intra-area cell for {label}")
            records.append(
                dict(
                    dataset="inter_area",
                    origin=origin,
                    destination=destination,
                    year=year,
                    product=product,
                    unit="Mt",
                    value=None if intra else flows[destination],
                    raw_value=row.get(c),
                    source_label=label.strip(),
                    destination_label=destinations[c],
                    original_unit=original_unit,
                    **({"intra_area_excluded": True} if intra else {}),
                )
            )
        published = value(row.get(total_column))
        if not close(sum(v for v in flows.values() if v is not None), published):
            raise ValueError(
                f"{name}: {product} row {label} does not add to its published Total"
            )
        totals.setdefault((product, "exports"), {})[origin] = published
    if {p for p, _ in seen} != {"crude_and_condensate", "refined_products"}:
        raise ValueError(f"{name}: missing crude or product matrix")
    for product in ("crude_and_condensate", "refined_products"):
        imports = totals.get((product, "imports"))
        if not imports:
            raise ValueError(f"{name}: missing {product} Total imports row")
        for destination in destination_ids.values():
            column = sum(
                r["value"] or 0
                for r in records
                if r["product"] == product and r["destination"] == destination
            )
            if not close(column, imports[destination]):
                raise ValueError(
                    f"{name}: {product} column {destination} does not add to Total imports"
                )
    meta = dict(
        sheet=name,
        title=title,
        year=year,
        unit="Mt",
        original_unit=original_unit,
        products=["crude_and_condensate", "refined_products"],
        notes=notes_after(rows, end),
        relationship="Bilateral origin area to destination area matrix for one year.",
    )
    if str(year) not in title:
        meta["title_note"] = (
            f'The sheet title is "{title}", but the workbook Contents lists this table for {year} '
            f"and its totals reconcile with {year} in the crude/product trade table."
        )
    return meta, records, totals


def reconcile(datasets, records, totals):
    """Cross-check the three tables wherever they publish the same area, year and unit."""
    by_key = {
        (r["dataset"], r["flow"], r["area"], r["year"], r["product"], r["unit"]): r[
            "value"
        ]
        for r in records
        if r["dataset"] != "inter_area"
    }
    checked = 0
    for (dataset, flow, area_id, year, product, unit), v in by_key.items():
        if (
            dataset != "area_trade"
            or product != "crude_and_condensate"
            or unit != "kb/d"
        ):
            continue
        movement = by_key.get(
            ("movements", flow, area_id, year, "crude_and_products", "kb/d")
        )
        products = by_key.get(
            ("area_trade", flow, area_id, year, "refined_products", "kb/d")
        )
        if movement is None or v is None or products is None:
            continue
        if not math.isclose(movement, v + products, rel_tol=1e-6, abs_tol=0.05):
            raise ValueError(f"EI oil trade tables disagree: {flow} {area_id} {year}")
        checked += 1
    inter = datasets.get("inter_area")
    if inter:
        for (product, flow), values in totals.items():
            for area_id, v in values.items():
                if area_id == "total":
                    area_id = "world"
                published = by_key.get(
                    ("area_trade", flow, area_id, inter["year"], product, "Mt")
                )
                if published is None:
                    continue
                if not close(published, v):
                    raise ValueError(
                        f"Inter-area {product} {flow} total for {area_id} does not match {inter['year']} trade table"
                    )
                checked += 1
    return checked


def parse_trade(content, source_url, *, edition=None):
    """Return the oil trade snapshot, or None when the workbook has none of these sheets."""
    found, contents_years = {}, {}
    for name, rows in sheets(content, all_sheets=True):
        if name == "Contents":
            for row in rows:
                for v in row.values():
                    m = isinstance(v, str) and re.match(
                        r"^Oil: Inter-area movements \(for (\d{4})\)", v.strip()
                    )
                    if m:
                        contents_years["inter_area"] = int(m[1])
        for key, pattern in (
            ("movements", MOVEMENTS),
            ("area_trade", AREA_TRADE),
            ("inter_area", INTER_AREA),
        ):
            if pattern.match(name):
                found[key] = (name, rows)
    if not found:
        return None
    missing = {"movements", "area_trade", "inter_area"} - set(found)
    if missing:
        raise ValueError(f"Incomplete EI oil trade sheets; missing {sorted(missing)}")
    datasets, records, totals = {}, [], {}
    datasets["movements"], part = parse_movements(*found["movements"])
    records += part
    datasets["area_trade"], part = parse_area_trade(*found["area_trade"])
    records += part
    datasets["inter_area"], part, totals = parse_inter_area(
        *found["inter_area"], contents_years.get("inter_area")
    )
    records += part
    checked = reconcile(datasets, records, totals)
    if not checked:
        raise ValueError("EI oil trade tables could not be reconciled")
    used = {r[k] for r in records for k in ("area", "origin", "destination") if k in r}
    labels = {}
    for label, (area_id, _, _) in AREAS.items():
        labels.setdefault(area_id, label)
    areas = {
        area_id: dict(
            label=labels[area_id], kind=kind, **({"country": iso2} if iso2 else {})
        )
        for area_id, kind, iso2 in {v for v in AREAS.values()}
        if area_id in used
    }
    return dict(
        schema_version=1,
        source="Energy Institute",
        source_url=source_url,
        edition=edition,
        frequency="annual",
        commodity="oil",
        products=PRODUCTS,
        areas=dict(sorted(areas.items())),
        datasets=datasets,
        reconciled_cells=checked,
        common_notes=COMMON_NOTES,
        limitations=[
            "Trade areas mix single countries and regions; regional values are never allocated to member countries.",
            "Intra-area trade (e.g. within Europe) is excluded, so area imports are not national imports for regions.",
            "Residual areas (Other ..., Rest of World) are complements of the areas listed in the same table and flow.",
            "Annual structural statistics; not comparable period-for-period with monthly customs trade.",
        ],
        records=records,
    )


def check(content):
    """Contract for the published oil trade snapshot; raises before anything is replaced."""
    data = content if isinstance(content, dict) else json.loads(content)
    if (
        data.get("schema_version") != 1
        or data.get("source") != "Energy Institute"
        or data.get("frequency") != "annual"
    ):
        raise ValueError("Invalid EI oil trade snapshot")
    areas, datasets = data["areas"], data["datasets"]
    for r in data["records"]:
        if (
            r["dataset"] not in datasets
            or r["product"] not in PRODUCTS
            or r["unit"] not in ("Mt", "kb/d")
        ):
            raise ValueError(f"Invalid EI oil trade record: {r}")
        if any(
            r.get(k) is not None and r[k] not in areas
            for k in ("area", "origin", "destination")
        ):
            raise ValueError(f"EI oil trade record uses an undeclared area: {r}")
        if ("origin" in r) != (r["dataset"] == "inter_area") or (
            r["value"] is not None and (not math.isfinite(r["value"]) or r["value"] < 0)
        ):
            raise ValueError(f"Invalid EI oil trade relationship or value: {r}")
    return data
