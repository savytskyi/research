"""Strict, caption/header driven MOMR extraction. Unknown layouts fail closed."""

import calendar
from datetime import datetime
from io import BytesIO
import math
import re
from urllib.parse import urlparse

INDEX = "https://www.opec.org/monthly-oil-market-report.html"
PARSER_VERSION = 1
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
COUNTRIES = {
    "Algeria",
    "Angola",
    "Congo",
    "Equatorial Guinea",
    "Gabon",
    "IR Iran",
    "Iraq",
    "Kuwait",
    "Libya",
    "Nigeria",
    "Saudi Arabia",
    "UAE",
    "Venezuela",
    "Ecuador",
    "Qatar",
    "Indonesia",
    "Azerbaijan",
    "Bahrain",
    "Brunei",
    "Kazakhstan",
    "Malaysia",
    "Mexico",
    "Oman",
    "Russia",
    "Sudan",
    "South Sudan",
}
ALIASES = {"IR Iran": "Iran", "UAE": "United Arab Emirates"}
NUMBER = r"(?:-?\d[\d,]*(?:\.\d+)?\*{0,2}|\.\.|–|—|-)"


def official(url):
    p = urlparse(url)
    if p.scheme != "https" or not (
        p.hostname == "opec.org" or (p.hostname or "").endswith(".opec.org")
    ):
        raise ValueError("Only official HTTPS OPEC sources are permitted")
    return url


def numeric(token):
    if token in {"..", "–", "—", "-"}:
        return None
    value = float(token.rstrip("*").replace(",", ""))
    if not math.isfinite(value):
        raise ValueError("Non-finite value")
    return value


def cells(line):
    match = re.fullmatch(
        r"\s*(\D.*?)\s{2,}(" + NUMBER + r"(?:\s+" + NUMBER + r")*)\s*", line
    )
    if not match:
        return None
    return re.sub(r"\s+", " ", match[1]).strip(), match[2].split()


def production_table(block, basis, page):
    header = re.search(
        r"^.*?((?:20\d{2}|[1-4]Q\d{2})\s+.*?(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{2}.*?)$",
        block,
        re.M,
    )
    if not header:
        raise ValueError(f"{basis}: missing production column header")
    periods = re.findall(
        r"20\d{2}|[1-4]Q\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{2}",
        header[1],
    )
    monthly = [
        (i, f"20{p[-2:]}-{MONTHS[p[:3].lower()]:02}")
        for i, p in enumerate(periods)
        if re.match(r"[A-Z][a-z]{2} ", p)
    ]
    if len(monthly) != 3 or monthly != sorted(monthly, key=lambda x: x[1]):
        raise ValueError("Expected three ordered production months")
    serial = [int(p[:4]) * 12 + int(p[-2:]) for _, p in monthly]
    if serial != list(range(serial[0], serial[0] + 3)):
        raise ValueError("Production month columns must be consecutive")
    rows, members, totals = [], [], {}
    in_opec = True
    for line in block.splitlines():
        # Some source PDFs collapse adjacent ".." cells into one dot run.
        # Each missing cell is exactly two dots; odd runs are ambiguous.
        def missing_cells(match):
            if len(match[0]) % 2:
                raise ValueError("Ambiguous missing-value dot run")
            return " " + " ".join([".."] * (len(match[0]) // 2)) + " "

        line = re.sub(r"\.{2,}", missing_cells, line)
        parsed = cells(line)
        if not parsed:
            continue
        country, tokens = parsed
        if country not in COUNTRIES and country not in {
            "Total OPEC",
            "Total Non-OPEC DoC",
            "Total DoC",
        }:
            raise ValueError(f"Unknown production row: {country}")
        if len(tokens) != len(periods) + 1:
            raise ValueError(f"{country}: production column count changed")
        if country == "Total OPEC":
            totals = {period: numeric(tokens[i]) for i, period in monthly}
            in_opec = False
        elif in_opec:
            members.append(country)
        values = [numeric(t) for t in tokens]
        bound = 100000 if country.startswith("Total ") else 20000
        if any(v is not None and not 0 <= v <= bound for v in values[:-1]):
            raise ValueError(f"{country}: production outside physical bounds")
        if (
            values[-1] is not None
            and values[-2] is not None
            and values[-3] is not None
            and abs(values[-2] - values[-3] - values[-1]) > 2
        ):
            raise ValueError(f"{country}: published change does not reconcile")
        for i, period in monthly:
            starred = "*" in tokens[i]
            rows.append(
                {
                    "country": ALIASES.get(country, country),
                    "period": period,
                    "value": None if starred else values[i],
                    "source_token": tokens[i],
                    "unit": "tb/d",
                    "basis": basis,
                    "quantity": "footnoted_unclassified"
                    if starred
                    else "crude_production",
                    "opec_member": country in members,
                    "page": page,
                    "published_change": values[-1] if i == monthly[-1][0] else None,
                }
            )
    if len(members) < 10 or not totals:
        raise ValueError("Missing OPEC country rows or total")
    if basis == "secondary":
        for period, total in totals.items():
            sample = [
                r["value"] for r in rows if r["opec_member"] and r["period"] == period
            ]
            if (
                total is None
                or any(v is None for v in sample)
                or abs(sum(sample) - total) > (len(sample) + 1) * 0.5
            ):
                raise ValueError(
                    "OPEC member sum does not reconcile with reported total"
                )
    return rows


def forecast_table(block, caption, page):
    year = int(re.search(r"in (20\d{2})", caption)[1])
    definition = (
        "world_oil_demand"
        if "World oil demand" in caption
        else "non_doc_liquids"
        if "Non-DoC" in caption
        else "non_opec_liquids"
    )
    expected = f"{year - 1} 1Q{str(year)[2:]} 2Q{str(year)[2:]} 3Q{str(year)[2:]} 4Q{str(year)[2:]} {year}"
    if expected not in re.sub(r"\s+", " ", block):
        raise ValueError("Forecast header changed")
    rows = []
    regions = set()
    for line in block.splitlines():
        parsed = cells(line)
        if not parsed:
            continue
        region, tokens = parsed
        if region.lower() in {"previous estimate", "revision"}:
            continue
        if region in regions:
            raise ValueError("Duplicate forecast region")
        regions.add(region)
        if len(tokens) not in {7, 8}:
            raise ValueError(f"{region}: forecast column count changed")
        values = [numeric(t) for t in tokens]
        if (
            any(v is None for v in values[:6])
            or abs(values[5] - values[0] - values[6]) > 0.031
        ):
            raise ValueError("Forecast annual growth does not reconcile")
        if not 0 <= values[5] <= 200:
            raise ValueError("Forecast outside physical bounds")
        for period, value in zip(
            [str(year - 1), *[f"{year}-Q{q}" for q in range(1, 5)], str(year)],
            values[:6],
        ):
            rows.append(
                {
                    "definition": definition,
                    "region": region,
                    "period": period,
                    "value": value,
                    "unit": "mb/d",
                    "page": page,
                }
            )
    if not any(
        r["region"]
        == (
            "Total World"
            if definition == "world_oil_demand"
            else "Total Non-DoC liquids production"
            if definition == "non_doc_liquids"
            else "Total non-OPEC supply"
        )
        for r in rows
    ):
        raise ValueError("Missing forecast aggregate")
    required = {
        "Americas",
        "of which US",
        "Europe",
        "Asia Pacific",
        "Total OECD",
        "China",
        "India",
        "Other Asia",
        "Latin America",
        "Middle East",
        "Africa",
        "Other Eurasia",
        "Other Europe",
        "Total Non-OECD",
    }
    if not required.issubset(regions):
        raise ValueError("Forecast region rows missing; incomplete table extraction")
    return rows


# OPEC types the caption separator as a hyphen or, since October 2026 (Table 5 – 7), an en/em dash.
CAPTION = re.compile(r"^Table\s+\d+\s*[-\u2013\u2014]\s*\d+\s*:\s*(.+)$", re.M)


def cover_dates(text):
    matches = re.findall(
        r"\b(\d{1,2}\s+(?:" + "|".join(calendar.month_name[1:]) + r")\s+20\d{2})\b",
        text,
        re.I,
    )
    return sorted(
        {
            datetime.strptime(" ".join(match.split()), "%d %B %Y").date().isoformat()
            for match in matches
        }
    )


def parse_pages(pages, vintage):
    dates = cover_dates(pages[0])
    if not dates:
        raise ValueError("Report publication date missing")
    matching = [day for day in dates if day[:7] == vintage]
    if len(matching) != 1:
        raise ValueError(
            "Report cover does not identify a unique publication date for this vintage"
        )
    released = matching[0]
    production, forecasts, basket, notes = [], [], [], []
    for page, text in enumerate(pages, 1):
        captions = list(CAPTION.finditer(text))
        for i, caption in enumerate(captions):
            title = caption[1].strip()
            block = text[
                caption.end() : captions[i + 1].start()
                if i + 1 < len(captions)
                else len(text)
            ]
            # Source/notes terminate table rows; preserve notes independently.
            data = re.split(
                r"^\s*(?:Notes?:|Sources?:)", block, maxsplit=1, flags=re.M
            )[0]
            if "crude oil production based on" in title:
                if "tb/d" not in title:
                    raise ValueError("Production unit changed")
                basis = (
                    "secondary"
                    if "secondary sources" in title
                    else "direct"
                    if "direct communication" in title
                    else None
                )
                if basis is None:
                    raise ValueError("Unknown production basis")
                production.extend(production_table(data, basis, page))
                notes.append({"page": page, "text": block[len(data) :].strip()})
            elif re.match(
                r"(World oil demand|Non-DoC liquids production|Non-OPEC.*supply) in 20\d{2}",
                title,
            ):
                if "mb/d" not in title:
                    raise ValueError("Forecast unit changed")
                forecasts.extend(forecast_table(data, title, page))
            elif title.startswith("OPEC Reference Basket and"):
                months = re.findall(
                    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{2})\b",
                    data,
                )
                row = next(
                    (
                        cells(line)
                        for line in data.splitlines()
                        if re.match(r"\s*ORB\s{2,}", line)
                    ),
                    None,
                )
                if len(months) < 2 or not row or len(row[1]) not in {5, 6}:
                    raise ValueError("ORB table layout changed")
                if len(row[1]) == 6 and "%" not in data[:600]:
                    raise ValueError("Unexpected ORB percent column")
                vals = [numeric(t) for t in row[1]]
                if (
                    any(v is None for v in vals)
                    or abs(vals[1] - vals[0] - vals[2]) > 0.021
                ):
                    raise ValueError("ORB change does not reconcile")
                basket.extend(
                    {
                        "period": f"20{yy}-{MONTHS[mm.lower()]:02}",
                        "value": value,
                        "unit": "USD/b",
                        "page": page,
                    }
                    for (mm, yy), value in zip(months[:2], vals[:2])
                )
    if (
        not production
        or not forecasts
        or not basket
        or not any(r["basis"] == "secondary" for r in production)
    ):
        raise ValueError("Required MOMR table missing; OCR/layout needs review")
    year, month = map(int, vintage.split("-"))
    expected = f"{year - (month == 1)}-{12 if month == 1 else month - 1:02}"
    if max(r["period"] for r in production) != expected:
        raise ValueError("Latest production month does not precede report vintage")
    keys = [(r["basis"], r["country"], r["period"]) for r in production]
    if len(keys) != len(set(keys)):
        raise ValueError("Duplicate production cells")
    return {
        "vintage": vintage,
        "released": released,
        "parser_version": PARSER_VERSION,
        "production": production,
        "forecasts": forecasts,
        "basket": basket,
        "notes": notes,
    }


def parse_pdf(content, vintage):
    from pypdf import PdfReader

    if not content.startswith(b"%PDF-"):
        raise ValueError("Expected PDF, received download/error page")
    reader = PdfReader(BytesIO(content))
    # Blank separator pages legitimately have no content stream. They cannot
    # supply any required table, which is still checked by parse_pages.
    return parse_pages(
        [
            page.extract_text(extraction_mode="layout") if "/Contents" in page else ""
            for page in reader.pages
        ],
        vintage,
    )
