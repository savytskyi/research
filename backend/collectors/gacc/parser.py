"""Parse inspected GACC Monthly Bulletin tables, failing closed on schema changes."""

import calendar
import math
import re
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup

INDEX = "http://english.customs.gov.cn/statics/report/monthly.html"
PRODUCTS = {
    "Crude petroleum oils": "CRUDE_OIL",
    "Crude petroleum oil": "CRUDE_OIL",
    "Refined petroleum products": "REFINED_PRODUCTS",
    "Gasoline": "GASOLINE",
    "Diesel oils": "DIESEL",
    "Diesel oil": "DIESEL",
    "Kerosene": "KEROSENE",
    "Other fuel oil": "OTHER_FUEL_OIL",
    "Aviation kerosene": "JET_FUEL",
    "Fuel oils": "FUEL_OIL",
    "Naphtha": "NAPHTHA",
}


def official_url(url, base=INDEX):
    url = urljoin(base, url)
    parsed = urlparse(url)
    if parsed.hostname != "english.customs.gov.cn" or parsed.scheme not in (
        "http",
        "https",
    ):
        raise ValueError(f"Unexpected official host: {url}")
    return url


def discover(html, base=INDEX):
    soup = BeautifulSoup(html, "html.parser")
    archives = {
        official_url(u, base)
        for u in re.findall(r'location\.replace\([\'"]([^\'"]+)[\'"]\)', html)
        if re.search(r"/monthly(?:\d{4})?\.html$", u)
    }
    tables = {}
    for row in soup.find_all("tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        if not cells:
            continue
        title = cells[0].get_text(" ", strip=True)
        for direction in ("Export", "Import"):
            if f"Major {direction} Commodities in Quantity and Value" in title:
                for a in row.find_all("a", href=True):
                    tables[official_url(a["href"], base)] = direction.lower() + "s"
    if not tables:
        raise ValueError(
            "No major commodity tables in GACC archive (blocked or schema changed)"
        )
    return sorted(archives), tables


def grid(table):
    """Expand actual HTML row/col spans, so header positions drive parsing."""
    occupied, result = {}, []
    for i, row in enumerate(table.find_all("tr")):
        j = 0
        for cell in row.find_all(["td", "th"], recursive=False):
            while (i, j) in occupied:
                j += 1
            text = " ".join(cell.get_text(" ", strip=True).split())
            height, width = int(cell.get("rowspan", 1)), int(cell.get("colspan", 1))
            for di in range(height):
                for dj in range(width):
                    occupied[i + di, j + dj] = text
            j += width
        cols = [c for r, c in occupied if r == i]
        result.append(
            [occupied.get((i, c), "") for c in range(max(cols) + 1)] if cols else []
        )
    return result


def quantity(value):
    value = str(value).strip().replace(",", "")
    if value in ("", "-", "—", "…", "..", "N/A"):
        return None
    try:
        number = float(value)
    except ValueError:
        raise ValueError(f"Invalid GACC physical quantity: {value!r}") from None
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"Invalid GACC physical quantity: {value!r}")
    return number


def tonnes(value, unit):
    factors = {"10000T": 10000, "T": 1}
    if unit not in factors:
        raise ValueError(f"Unverified GACC quantity unit: {unit}")
    return None if value is None else value * factors[unit]


def parse_table(html, source_url, expected_direction=None):
    soup = BeautifulSoup(html, "html.parser")
    title = " ".join(soup.get_text(" ", strip=True).split())
    matches = list(
        re.finditer(
            r"Major (Export|Import) Commodities in Quantity and Value\s*[,，]\s*(?:1\s*-\s*)?(\d{1,2})\.\s*(\d{4})",
            title,
        )
    )
    if len({m.groups() for m in matches}) > 1:
        raise ValueError("Conflicting table dates or directions on GACC page")
    match = matches[0] if matches else None
    if not match:
        raise ValueError(f"Unrecognized GACC table title: {title}")
    title = match[0]
    direction, month, year = match[1].lower() + "s", int(match[2]), int(match[3])
    if expected_direction and direction != expected_direction:
        raise ValueError("Import/export archive and table disagree")
    calendar.monthrange(year, month)
    period = f"{year:04d}-{month:02d}-01"
    published = re.search(
        r"\b(20\d{2})/(\d{2})/(\d{2})\b", soup.get_text(" ", strip=True)
    )
    published_at = "-".join(published.groups()) if published else None
    if published_at is None:
        legacy_date = re.search(
            r"\b(\d{2})/(\d{2})/(20\d{2})\b", soup.get_text(" ", strip=True)
        )
        if legacy_date:
            published_at = f"{legacy_date[3]}-{legacy_date[1]}-{legacy_date[2]}"
    candidates = [
        t
        for t in soup.find_all("table")
        if "Commodity" in t.get_text() and "Quantity" in t.get_text()
    ]
    if len(candidates) != 1:
        raise ValueError("Expected exactly one commodity quantity table")
    rows = grid(candidates[0])
    header = next((i for i, r in enumerate(rows) if "Commodity" in r), None)
    if header is None or header + 1 >= len(rows):
        raise ValueError("Missing commodity header")
    upper, lower = rows[header], rows[header + 1]
    commodity_col = upper.index("Commodity")
    unit_col = next(
        (i for i, v in enumerate(upper) if v.replace(" ", "") == "QuantityUnit"), None
    )

    def column(group):
        found = [
            i
            for i, (a, b) in enumerate(zip(upper, lower))
            if a.replace(" ", "") == group and b == "Quantity"
        ]
        if len(found) > 1:
            raise ValueError("Ambiguous quantity columns")
        return found[0] if found else None

    monthly, ytd = column(str(month)), column(f"1to{month}")
    # Older official HTML omits the numeral after '1to'. It still explicitly
    # identifies YTD; the dated table title supplies the end month. Blank
    # monthly groups are NOT treated as verified monthly observations.
    if ytd is None:
        ytd = column("1to")
    if monthly is None and ytd is None:
        raise ValueError("No verified monthly/YTD physical quantity columns")
    if unit_col is None:
        raise ValueError("Missing per-commodity quantity unit")
    observations = []
    seen_products = set()
    for row in rows[header + 2 :]:
        if len(row) <= commodity_col or row[commodity_col] not in PRODUCTS:
            continue
        product = PRODUCTS[row[commodity_col]]
        if product in seen_products:
            raise ValueError(f"Duplicate petroleum commodity: {product}")
        seen_products.add(product)
        unit = row[unit_col]
        raw = quantity(row[monthly]) if monthly is not None else None
        cumulative = quantity(row[ytd]) if ytd is not None else None
        observations.append(
            dict(
                period=period,
                series=f"CHINA_{product}_{direction.upper()}",
                product=product,
                official_commodity=row[commodity_col],
                direction=direction,
                value=tonnes(raw, unit),
                ytd_tonnes=tonnes(cumulative, unit),
                original_value=raw,
                original_ytd_value=cumulative,
                original_unit=unit,
                units="metric_tonnes",
                canonical_unit="metric_tonnes",
                country="CN",
                frequency="monthly",
                source="GACC / China Customs",
                source_url=official_url(source_url),
                published_at=published_at,
                title=title,
                derivation="reported_monthly" if raw is not None else "unavailable",
                previous_ytd_source_url=None,
            )
        )
    required = (
        {"REFINED_PRODUCTS", "GASOLINE", "DIESEL"}
        if direction == "exports"
        else {"CRUDE_OIL", "REFINED_PRODUCTS"}
    )
    found_products = {r["product"] for r in observations}
    if not required.issubset(found_products) or (
        direction == "exports"
        and not found_products.intersection({"JET_FUEL", "KEROSENE"})
    ):
        raise ValueError("Required petroleum rows missing")
    return observations


def latest_input_date(*values):
    """All inputs must have known dates; this is not a reconstructed vintage."""
    return max(values) if values and all(values) else None


def select_evidence(rows):
    """Resolve duplicate pages deterministically; direct monthly takes priority.

    Revisions of the SAME page are replaced by the sync before this function.
    Across different pages prefer direct physical monthly evidence, then latest
    dated publication; never let URL traversal order choose an observation.
    """

    def rank(row):
        direct = (
            row.get("derivation") == "reported_monthly" and row.get("value") is not None
        )
        return (direct, row.get("published_at") or "", row.get("source_url") or "")

    indexed = {}
    for row in rows:
        key = (row["series"], row["period"])
        if key not in indexed or rank(row) > rank(indexed[key]):
            indexed[key] = dict(row)
    return indexed


def monthly_observations(rows):
    """Direct monthly wins; only adjacent same-year YTD can fill a missing month."""
    indexed = select_evidence(rows)
    result = []
    for (series, period), row in sorted(indexed.items()):
        row["available_date"] = row.get("published_at")
        row["availability_quality"] = (
            "Latest posted input publication date; historical vintages unknown"
        )
        # Recompute derived rows after YTD revisions; never reuse a stale difference.
        if row.get("derivation") != "reported_monthly":
            row["value"] = None
            row["previous_ytd_source_url"] = None
            row["previous_ytd_published_at"] = None
            row["previous_ytd_tonnes"] = None
            ytd = row.get("ytd_tonnes")
            year, month = int(period[:4]), int(period[5:7])
            if ytd is not None and math.isfinite(ytd):
                if month == 1:
                    row.update(value=ytd, derivation="january_ytd")
                else:
                    previous = indexed.get((series, f"{year:04d}-{month - 1:02d}-01"))
                    if previous and previous.get("ytd_tonnes") is not None:
                        delta = ytd - previous["ytd_tonnes"]
                        if math.isfinite(delta) and delta >= 0:
                            row.update(
                                value=delta,
                                derivation="ytd_difference",
                                previous_ytd_source_url=previous["source_url"],
                                previous_ytd_published_at=previous.get("published_at"),
                                previous_ytd_tonnes=previous["ytd_tonnes"],
                                available_date=latest_input_date(
                                    row.get("published_at"),
                                    previous.get("published_at"),
                                ),
                            )
        if row.get("value") is not None and math.isfinite(row["value"]):
            result.append(row)
    return result
