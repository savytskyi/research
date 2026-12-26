"""Parsers for original statistical releases and Philadelphia Fed vintage matrices."""

from calendar import monthrange
from datetime import date, datetime, timedelta
from io import BytesIO
from zipfile import ZipFile
import re

from backend.markets.macro_market.calendar_sources import embargo_time, html, words
from backend.markets.macro_market.publisher_vintages import Edition, Reading

MONTH = r"January|February|March|April|May|June|July|August|September|October|November|December"
LONG_DATE = rf"(?:{MONTH})\s+\d{{1,2}},\s+\d{{4}}"
NUM = r"[+-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)"
SA = "Seasonally adjusted"
MOM = "Percent, month over month"
REPORT_CODES = {
    "us-cpi": "CPI_MOM",
    "us-core-cpi": "CORE_CPI_MOM",
    "us-payrolls": "PAYEMS_CHANGE",
    "us-unemployment": "UNRATE",
    "us-gdp": "GDP_SAAR_GROWTH",
    "us-pce": "PCE_MOM",
    "us-retail": "RSAFS_HEADLINE",
    "us-housing": "HOUST",
    "us-claims": "ICSA",
    "us-production": "INDPRO",
}


def english_day(text):
    return datetime.strptime(text, "%B %d, %Y").date()


def month_period(text):
    return datetime.strptime(text.title(), "%B %Y").date().isoformat()


def signed(direction, value):
    return (
        "-" if direction.lower() in ("decreased", "declined", "fell", "dropped") else ""
    ) + value


def bls(content, slug, day):
    text = " ".join(words(html(content)).split())
    if re.search(
        r"\bBLS (?:reissued|republished|corrected) this (?:news )?release\b"
        r"|\bthis (?:news )?release was (?:reissued|republished|corrected)\b",
        text,
        re.I,
    ):
        raise ValueError(f"BLS identifies this as a replacement edition: {slug} {day}")
    title = "CONSUMER PRICE INDEX" if slug == "cpi" else "THE EMPLOYMENT SITUATION"
    match = re.search(rf"{title}\s*[-–—]+\s*((?:{MONTH}) \d{{4}})", text, re.I)
    if not match:
        raise ValueError(f"Missing BLS reference period: {slug} {day}")
    period = month_period(match[1])
    month = match[1].split()[0]
    body = text[match.end() : match.end() + 2000]
    stamp = embargo_time(content, day)
    if not stamp:
        raise ValueError(f"Missing BLS embargo notice: {slug} {day}")
    rows = []
    if slug == "cpi":
        for code, label in (
            ("CPI_MOM", r"Consumer Price Index for All Urban Consumers \(CPI-U\)"),
            ("CORE_CPI_MOM", r"(?:index for )?all items less food and energy"),
        ):
            value = re.search(
                rf"{label}\s+(rose|increased|declined|decreased|fell) ({NUM}) percent in {month}\b",
                body,
                re.I,
            )
            if value:
                rows.append(
                    Reading(
                        code, period, signed(*value.groups()), MOM, f"CPI-U, {SA}", True
                    )
                )
            elif re.search(
                rf"{label}\s+(?:was unchanged|was unchanged over the month) in {month}\b",
                body,
                re.I,
            ):
                rows.append(Reading(code, period, "0.0", MOM, f"CPI-U, {SA}", True))
    else:
        payroll = re.search(
            rf"Total nonfarm payroll employment (increased|rose|declined|decreased|fell) (?:by )?({NUM}) in {month}\b",
            body,
            re.I,
        )
        if payroll:
            count = float(signed(*payroll.groups()).replace(",", "")) / 1000
            rows.append(
                Reading(
                    "PAYEMS_CHANGE",
                    period,
                    str(count),
                    "Thousands, month-over-month change",
                    f"CES total nonfarm, {SA}",
                    True,
                )
            )
        unemployment = re.search(
            rf"unemployment rate[^.;]{{0,42}}?\b(?:at|to|was) ({NUM}) percent",
            body[:450],
            re.I,
        )
        if unemployment:
            rows.append(
                Reading(
                    "UNRATE",
                    period,
                    unemployment[1],
                    "Percent",
                    f"CPS civilian unemployment, {SA}",
                    True,
                )
            )
    return Edition(f"{slug}/{day}", day, tuple(rows), "timestamp", stamp)


def bea(content, day):
    doc = html(content)
    stamp = embargo_time(content, day)
    title_node = next((h for h in doc.select("h1") if words(h) != "News Release"), None)
    if not stamp or not title_node:
        raise ValueError(f"Missing BEA edition date or title: {day}")
    title = words(title_node)
    body = doc.select_one(".field--name-body")
    text = " ".join(words(body).split()) if body else ""
    rows = []
    if match := re.fullmatch(
        rf"Personal Income and Outlays, ((?:{MONTH}) \d{{4}})", title
    ):
        period = month_period(match[1])
        headline = re.search(
            rf"From the preceding month, the PCE price index(?: for (?:{MONTH}))? (increased|decreased|rose|fell) ({NUM}) percent",
            text,
            re.I,
        )
        if headline:
            rows.append(
                Reading(
                    "PCE_MOM",
                    period,
                    signed(*headline.groups()),
                    MOM,
                    f"NIPA chain-type PCE price index, {SA}",
                    True,
                )
            )
    elif re.match(r"^(?:Gross Domestic Product, [1-4]|GDP [(])", title, re.I) and (
        match := re.search(r"([1-4])(?:st|nd|rd|th) Quarter (\d{4})", title, re.I)
    ):
        period = date(int(match[2]), 3 * int(match[1]) - 2, 1).isoformat()
        headline = re.search(
            rf"Real gross domestic product \(GDP\) (increased|decreased|rose|fell)(?: at an annual rate of)? ({NUM}) percent",
            text[:900],
            re.I,
        )
        # BEA changed the lead convention to quarterly (nonannualized) growth.
        if headline and "at an annual rate of" in headline[0]:
            rows.append(
                Reading(
                    "GDP_SAAR_GROWTH",
                    period,
                    signed(*headline.groups()),
                    "Percent, quarter over quarter at annual rate",
                    "NIPA real GDP, seasonally adjusted annual rate",
                    bool(re.search(r"advance estimate", title, re.I)),
                )
            )
    return Edition(title, day, tuple(rows), "timestamp", stamp)


def board_date(doc):
    stamp = doc.select_one(".dates, #release-date, .release-date")
    text = words(stamp) if stamp else " ".join(words(doc).split())
    match = re.search(rf"Release Date:\s*({LONG_DATE})", text, re.I)
    if not match:
        raise ValueError("Missing Board release date")
    return english_day(match[1])


def cells(row):
    return row.find_all(["td", "th"], recursive=False)


def board_rates(content, release, expected=None):
    doc = html(content)
    day = board_date(doc)
    if expected and day != expected:
        raise ValueError("Board release date differs from archive link")
    if release == "h10":
        row = next(
            r
            for r in doc.select("tr")
            if re.fullmatch(r"1\) BROAD", words(cells(r)[0]))
            if cells(r)
        )
        entries = cells(row)
        if words(entries[1]) != "JAN06=100":
            raise ValueError("Unreviewed broad dollar index base")
        table = row.find_parent("table")
        headers = cells(table.select_one("thead tr"))[2:]
        periods = []
        for header in headers:
            token = words(header).replace(".", "")
            month, number = token.split()
            probe = datetime.strptime(
                f"{day.year} {month[:3]} {number}", "%Y %b %d"
            ).date()
            periods.append(probe if probe < day else probe.replace(year=day.year - 1))
        readings = (
            (
                "DTWEXBGS",
                periods,
                entries[2:],
                "Index Jan 2006=100",
                "Nominal daily broad trade-weighted U.S. dollar index, H.10 broad basket",
            ),
        )
    else:
        readings = []
        for label, code in (("Inflation indexed", "DFII10"), ("Nominal", "DGS10")):
            marker = next(
                r
                for r in doc.select("tr")
                if cells(r)
                and words(cells(r)[0]).startswith(label)
                and words(cells(r)[0]).split()[0] in ("Nominal", "Inflation")
                and all(not words(c) for c in cells(r)[1:])
            )
            values = next(
                r
                for r in marker.find_next_siblings("tr")
                if cells(r) and words(cells(r)[0]) == "10-year"
            )
            headers = cells(marker.find_parent("table").select_one("thead tr"))[1:]
            periods = [
                datetime.strptime(t, "%Y %b %d").date()
                for h in headers
                if re.fullmatch(r"\d{4} [A-Za-z]{3} \d{1,2}", (t := words(h)))
            ]
            method = "Inflation-indexed" if code == "DFII10" else "Nominal"
            readings.append(
                (
                    code,
                    periods,
                    cells(values)[1 : 1 + len(periods)],
                    "Percent",
                    f"{method} Treasury 10-year constant maturity, investment basis",
                )
            )
    rows = []
    for code, periods, values, unit, methodology in readings:
        if (
            len(periods) != len(values)
            or not periods
            or any(not 0 < (day - p).days <= 14 for p in periods)
        ):
            raise ValueError("Unexpected Board daily observation window")
        rows.extend(
            Reading(code, str(p), token, unit, methodology)
            for p, cell in zip(periods, values)
            if re.fullmatch(NUM, token := words(cell))
        )
    return Edition(f"{release}/{day}", day, tuple(rows))


# Variable, workbook basename, observation frequency, level units, historical definition.
RTDSM = {
    "CPIAUCSL": (
        "PCPI",
        "pcpimvmd",
        "M",
        "Index",
        "CPI-U all items, seasonally adjusted; base per vintage",
    ),
    "CPILFESL": (
        "PCPIX",
        "pcpixmvmd",
        "M",
        "Index",
        "CPI-U less food and energy, seasonally adjusted; base per vintage",
    ),
    "INDPRO": (
        "IPT",
        "iptmvmd",
        "M",
        "Index",
        "Total industrial production, seasonally adjusted; base varies by vintage",
    ),
    "GDPC1": (
        "ROUTPUT",
        "routputmvqd",
        "Q",
        "Billions of real dollars",
        "Real GNP/GDP; NIPA definition and base vary by vintage; seasonally adjusted",
    ),
    "UNRATE": (
        "RUC",
        "rucqvmd",
        "M",
        "Percent",
        "CPS civilian unemployment, seasonally adjusted",
    ),
    "PAYEMS": (
        "EMPLOY",
        "employmvmd",
        "M",
        "Thousands of Persons",
        "CES total nonfarm, seasonally adjusted",
    ),
    "HOUST": (
        "HSTARTS",
        "hstartsmvmd",
        "M",
        "Thousands of Units",
        "Total private housing starts, seasonally adjusted annual rate",
    ),
}


def rtdsm(content, code):
    from openpyxl import load_workbook

    variable, filename, frequency, unit, methodology = RTDSM[code]
    cadence = filename[-4].upper()
    # Some publisher workbooks have a date-only value in the document's
    # modified-time metadata. That metadata carries no vintage evidence.
    sanitized = BytesIO()
    with ZipFile(BytesIO(content)) as original, ZipFile(sanitized, "w") as copy:
        for name in original.namelist():
            if name != "docProps/core.xml":
                copy.writestr(name, original.read(name))
    workbook = load_workbook(sanitized, read_only=True, data_only=True)
    try:
        table = workbook.active.iter_rows(values_only=True)
        columns = list(next(table))
        if columns.pop(0) != "DATE":
            raise ValueError("Missing RTDSM date header")
        window = []
        for header in columns:
            match = re.fullmatch(
                rf"{variable}(\d{{2}}){cadence}(\d{{1,2}})", str(header)
            )
            if not match:
                raise ValueError(f"Invalid RTDSM vintage label: {header}")
            short_year, number = map(int, match.groups())
            year = 1900 + short_year if short_year >= 60 else 2000 + short_year
            month = number if cadence == "M" else number * 3
            window.append(date(year, month, monthrange(year, month)[1]))
        if window != sorted(set(window)):
            raise ValueError("Invalid RTDSM column order")
        buckets = [[] for _ in window]
        for label, *values in table:
            if label is None and all(value is None for value in values):
                continue
            match = re.fullmatch(
                rf"(\d{{4}}):{'Q' if frequency == 'Q' else 'M?'}(\d{{1,2}})", str(label)
            )
            if not match:
                raise ValueError(f"Invalid RTDSM observation: {label}")
            year, number = map(int, match.groups())
            month = number if frequency == "M" else 3 * number - 2
            period = date(year, month, 1)
            for index, value in enumerate(values):
                if value in (None, "", "#N/A", "NA"):
                    continue
                if period >= window[index]:
                    raise ValueError(f"Observation after RTDSM vintage: {label}")
                buckets[index].append(
                    Reading(code, str(period), str(value), unit, methodology)
                )
        return [
            Edition(label, day, tuple(rows), "month" if cadence == "M" else "quarter")
            for label, day, rows in zip(columns, window, buckets)
            if rows
        ]
    finally:
        workbook.close()


def industrial_production(content, expected):
    doc = html(content)
    day = board_date(doc)
    if day != expected:
        raise ValueError("G.17 edition date differs from archive link")
    table = doc.select_one(
        'table[title="Industrial Production and Capacity Utilization: Summary"]'
    )
    if not table or "Seasonally adjusted" not in words(table.parent):
        raise ValueError("Missing G.17 seasonally adjusted summary")
    levels = next(
        (
            r
            for r in table.select("tr")
            if cells(r) and words(cells(r)[0]) == "Total index"
        ),
        None,
    )
    if not levels:
        raise ValueError("Missing G.17 total production index")
    rows = []
    headers = {h["id"]: h for h in table.select("thead th[id]")}
    for cell in cells(levels)[1:]:
        unit, *references = cell.get("headers", [])
        base = headers.get(unit)
        if not base or not re.fullmatch(r"\d{4}\s*=\s*100", words(base)):
            continue
        level_headers = [headers[key] for key in references if key in headers]
        labels = [words(header) for header in level_headers]
        combined = re.match(r"^(\d{4})\s+([A-Za-z]{3})", labels[0]) if labels else None
        if combined:
            year, month = combined.groups()
        elif len(labels) == 2 and re.fullmatch(r"\d{4}", labels[0]):
            year = labels[0]
            match = re.match(r"[A-Za-z]{3}", labels[1])
            if not match:
                raise ValueError("Invalid G.17 month header")
            month = match[0]
        else:
            raise ValueError("Missing G.17 level header")
        marker = level_headers[-1]
        period = datetime.strptime(f"{month} {year}", "%b %Y").date().isoformat()
        rows.append(
            Reading(
                "INDPRO",
                period,
                words(cell),
                words(base),
                "G.17 total industrial production, seasonally adjusted",
                bool(marker.select_one('abbr[title="preliminary"]'))
                or words(marker).endswith("[p]"),
            )
        )
    return Edition(f"g17/{day}", day, tuple(rows))


def pdf_front(content, pages=1):
    from pypdf import PdfReader

    front = PdfReader(BytesIO(content)).pages[:pages]
    return " ".join(" ".join(page.extract_text() for page in front).split())


def _claims_count(field):
    value = field.strip()
    if "," in value:
        # PDF extraction can insert spaces within comma-grouped counts. Use
        # the printed grouping to distinguish these from adjacent numbers.
        value = value.replace(" ", "")
        valid = re.fullmatch(r"[1-9][0-9]{0,2}(?:,[0-9]{3})+", value)
    else:
        valid = re.fullmatch(r"0|[1-9][0-9]*", value)
    if not valid:
        raise ValueError(f"Invalid claims count: {field!r}")
    return value


# A decimal point or a separator inside a malformed number cannot terminate a
# field. Use the surrounding sentence to delimit it before checking its syntax.
_CLAIMS_SENTENCE_END = r"\.(?= [A-Za-z]|$)"
_CLAIMS_PRIOR_WEEK = r"pre ?vious w ?eek['’]s"
_CLAIMS_SECTION_END = (
    r"\b4 *[-–] *week moving av ?erage\b"
    r"|\badvance seasonally adjusted insured unemployment\b"
    r"|\bUNADJUSTED DATA\b"
)


def _claims_revision(initial_claims):
    marker = rf"\bThe {_CLAIMS_PRIOR_WEEK} level was revised\b"
    matches = list(re.finditer(marker, initial_claims, re.I))
    if not matches and not re.search(
        rf"\b{_CLAIMS_PRIOR_WEEK} revised level\b", initial_claims, re.I
    ):
        return None
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous initial claims revision")

    revision = re.match(
        rf" (up|down) by (.+?) from (.+?) to (.+?){_CLAIMS_SENTENCE_END}",
        initial_claims[matches[0].end() :],
        re.I,
    )
    if not revision:
        raise ValueError("Malformed initial claims revision")
    direction, *fields = revision.groups()
    change, previous, revised = map(_claims_count, fields)
    delta, old, new = (
        int(value.replace(",", "")) for value in (change, previous, revised)
    )
    if not delta or new - old != (delta if direction.lower() == "up" else -delta):
        raise ValueError("Inconsistent initial claims revision")
    return revised


def claims(content, expected=None):
    text = pdf_front(content, pages=2)
    clock = re.search(
        rf"EMBARGOED UNTIL\s+(\d{{1,2}}:\d{{2}})\s*A\.M\.\s*\(Eastern\)\s*\w+,\s*({LONG_DATE})",
        text,
        re.I,
    )
    pattern = (
        rf"In the week ending ((?:{MONTH}) \d{{1,2}}), the advance figure "
        r"for seasonally adjusted initial claims was "
    )
    headlines = list(
        re.finditer(pattern.replace("advance", r"a ?dv ?ance"), text, re.I)
    )
    if not clock or len(headlines) != 1:
        raise ValueError(
            "Missing or ambiguous claims publication notice or advance figure"
        )
    headline = headlines[0]
    initial_claims = re.split(
        _CLAIMS_SECTION_END, text[headline.end() :], maxsplit=1, flags=re.I
    )
    # The next section starts after the preceding sentence's period. Remove
    # trailing space so a period at the end of this section still delimits it.
    initial_claims = initial_claims[0].rstrip()
    total = re.match(
        rf"(.+?)(?:, *(?=an? (?:increase|decrease) of\b|unchanged from\b)|{_CLAIMS_SENTENCE_END})",
        initial_claims,
        re.I,
    )
    if not total:
        raise ValueError("Missing complete advance claims count")
    count = _claims_count(total[1])

    day = english_day(clock[2])
    if expected and day != expected:
        raise ValueError("Claims edition differs from archive listing")
    period = english_day(f"{headline[1]}, {day.year}")
    if period >= day:
        period = period.replace(year=day.year - 1)
    if not 0 < (day - period).days <= 14:
        raise ValueError("Unexpected claims week")
    from backend.markets.macro_market.calendar_sources import local_at

    methodology = "ETA advance initial claims, seasonally adjusted"
    if re.search(
        r"\bREVISION TO SEASONAL ADJUSTMENT FACTORS\b", text[: headline.start()]
    ) and not re.search(pattern, pdf_front(content), re.I):
        methodology += ", with revised factors announced in this edition"
    rows = [Reading("ICSA", str(period), count, "Claims", methodology, True)]
    revised = _claims_revision(initial_claims[total.end() :])
    if revised is not None and (day - period).days <= 7:
        rows.append(
            Reading(
                "ICSA", str(period - timedelta(days=7)), revised, "Claims", methodology
            )
        )
    return Edition(
        f"claims/{day}",
        day,
        tuple(rows),
        "timestamp",
        local_at(day, clock[1].zfill(5), "America/New_York"),
    )


def census(content, kind, expected_period=None):
    text = pdf_front(content)
    release = re.search(
        rf"FOR RELEASE AT\s+(\d{{1,2}}:\d{{2}})\s*A\.?M\.?\s*E[DS]T,?\s*\w+,\s*({LONG_DATE})",
        text,
        re.I,
    )
    if not release:
        raise ValueError("Missing Census release notice")
    day = english_day(release[2])
    if kind == "housing":
        title = re.search(
            rf"NEW RESIDENTIAL CONSTRUCTION,?\s+((?:{MONTH}) \d{{4}})", text, re.I
        )
        headline = re.search(
            rf"Privately-owned housing starts in (?:{MONTH}) were at a seasonally adjusted annual rate of ({NUM})",
            text,
            re.I,
        )
        unit, method, code = (
            "Thousands of Units",
            "Total privately owned starts, seasonally adjusted annual rate",
            "HOUST",
        )
        scale = 1000
    else:
        title = re.search(
            rf"Advance estimates of U\.S\. retail and food services sales for ((?:{MONTH}) \d{{4}}), adjusted",
            text,
            re.I,
        )
        headline = re.search(
            rf"Advance estimates of U\.S\. retail and food services sales for (?:{MONTH}) \d{{4}}, adjusted for seasonal variation and holiday and trading-day differences, but not for price changes, were \$({NUM}) billion",
            text,
            re.I,
        )
        unit, method, code = (
            "Millions of Dollars",
            "Advance U.S. retail and food services sales, seasonally adjusted, nominal",
            "RSAFS",
        )
        scale = 0.001
    if not title or not headline:
        raise ValueError(f"Unrecognized Census {kind} advance release")
    period = month_period(title[1])
    if expected_period and period != expected_period:
        raise ValueError("Census reference period differs from its archive link")
    from decimal import Decimal
    from backend.markets.macro_market.calendar_sources import local_at

    # Headline retail totals are rounded. Keep the published precision and the
    # published billions rather than inventing a precise catalog-level reading.
    if kind == "retail":
        unit, code, scale = "Billions of Dollars", "RSAFS_HEADLINE", 1
    rows = (
        Reading(
            code,
            period,
            str(Decimal(headline[1].replace(",", "")) / Decimal(scale)),
            unit,
            method,
            True,
        ),
    )
    return Edition(
        f"{kind}/{day}",
        day,
        rows,
        "timestamp",
        local_at(day, release[1].zfill(5), "America/New_York"),
    )


def bea_tables(content, edition):
    """Read level tables only from the workbook linked by this release."""
    from openpyxl import load_workbook

    is_pce = edition.label.startswith("Personal Income and Outlays")
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        table = workbook["Table 5" if is_pce else "Table 3"]
        title = (
            "Price Indexes for Personal Consumption Expenditures"
            if is_pce
            else "Gross Domestic Product: Level and Change"
        )
        rows = list(table.iter_rows(values_only=True))
        if not any(title in str(row[0]) for row in rows[:5]):
            raise ValueError("Unexpected BEA level table")
        headers = [row for row in rows if row[0] == "Line"]
        labels, years = headers[-1], headers[-2]
        reference = max((r.period for r in edition.readings), default=None)
        readings = []
        if is_pce:
            level_header = next(
                row for row in rows if "Chain-type price indexes" in str(row[1])
            )
            base = re.search(r"\d{4}\s*=\s*100", level_header[1])
            if not base:
                raise ValueError("Missing BEA PCE base year")
            for line, code, name in (
                (1, "PCEPI", "Personal consumption expenditures (PCE)"),
                (6, "PCEPILFE", "PCE excluding food and energy"),
            ):
                values = next(row for row in rows if row[:2] == (line, name))
                for index, (year, label) in enumerate(zip(years, labels)):
                    if not isinstance(year, int) or not isinstance(label, str):
                        continue
                    month = datetime.strptime(label[:3].title(), "%b").month
                    period = str(date(year, month, 1))
                    value = values[index]
                    if isinstance(value, (int, float)):
                        readings.append(
                            Reading(
                                code,
                                period,
                                str(value),
                                "Index " + base[0],
                                f"NIPA chain-type {name} price index, seasonally adjusted",
                                period == reference,
                            )
                        )
        else:
            values = next(
                row for row in rows if row[:2] == (1, "Gross domestic product (GDP)")
            )
            for base, adjustment, year, quarter, value in zip(
                headers[0], headers[1], years, labels, values
            ):
                if not (
                    re.fullmatch(r"Billions of chained \(\d{4}\) dollars", str(base))
                    and adjustment == "Seasonally adjusted at annual rates"
                    and isinstance(year, int)
                    and re.fullmatch(r"Q[1-4]", str(quarter))
                    and isinstance(value, (int, float))
                ):
                    continue
                period = str(date(year, int(quarter[1]) * 3 - 2, 1))
                readings.append(
                    Reading(
                        "GDPC1",
                        period,
                        str(value),
                        base,
                        "NIPA real GDP, seasonally adjusted annual rate",
                        period == reference
                        and "advance estimate" in edition.label.lower(),
                    )
                )
        return Edition(
            edition.label,
            edition.day,
            tuple(readings),
            edition.precision,
            edition.released_at,
        )
    finally:
        workbook.close()


def bea_nipa_pce(content, edition):
    """Read monthly PCE levels from an official, dated NIPA archive workbook."""
    from openpyxl import load_workbook

    reference = next((r.period for r in edition.readings if r.code == "PCE_MOM"), None)
    if reference is None:
        raise ValueError("No matching BEA PCE release period")
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        table = workbook["T20804-M"].values
        title, unit, span, author, published, _, _, columns = [
            next(table) for _ in range(8)
        ]
        if (
            title[0]
            != "Table 2.8.4. Price Indexes for Personal Consumption Expenditures by Major Type of Product, Monthly"
            or author[0] != "Bureau of Economic Analysis"
            or columns[0] != "Line"
        ):
            raise ValueError("Unexpected BEA NIPA PCE table")
        base = re.fullmatch(
            r"\[Index numbers, (\d{4}=100); seasonally adjusted\]", str(unit[0])
        )
        day = re.fullmatch(rf"Data published ({LONG_DATE})", str(published[0]))
        end = re.fullmatch(
            r"Monthly data from \d{4}M\d{2} to (\d{4})M(\d{2})", str(span[0])
        )
        if not base or not day or english_day(day[1]) != edition.day:
            raise ValueError(
                "BEA NIPA table has no matching published edition date or basis"
            )
        if not end or f"{end[1]}-{end[2]}-01" != reference:
            raise ValueError(
                "BEA NIPA table does not cover the edition reference month"
            )
        wanted = {
            ("1", "DPCERG"): ("PCEPI", "personal consumption expenditures"),
            ("25", "DPCCRG"): ("PCEPILFE", "PCE excluding food and energy"),
        }
        readings = []
        complete = set()
        for line, _, tag, *values in table:
            spec = wanted.get((str(line), tag))
            if spec is None:
                continue
            code, name = spec
            for label, value in zip(columns[3:], values):
                if not isinstance(value, (int, float)):
                    continue
                match = re.fullmatch(r"(\d{4})M(0[1-9]|1[0-2])", str(label))
                if not match:
                    raise ValueError("Invalid BEA NIPA observation month")
                period = f"{match[1]}-{match[2]}-01"
                if period > reference:
                    raise ValueError(
                        "BEA NIPA observation follows the edition reference month"
                    )
                if period == reference:
                    complete.add(code)
                readings.append(
                    Reading(
                        code,
                        period,
                        str(value),
                        "Index " + base[1],
                        f"NIPA chain-type {name} price index, seasonally adjusted",
                        period == reference,
                    )
                )
        if complete != {"PCEPI", "PCEPILFE"}:
            raise ValueError("BEA NIPA archive lacks one or both reference levels")
        # A dated workbook establishes the day; the workbook does not state its release time.
        return Edition(edition.label, edition.day, tuple(readings))
    finally:
        workbook.close()


def bea_nipa_gdp(content, edition):
    """Read quarterly real GDP levels from an official, dated NIPA archive workbook."""
    from decimal import Decimal
    from openpyxl import load_workbook

    reference = next(
        (r.period for r in edition.readings if r.code == "GDP_SAAR_GROWTH"), None
    )
    if reference is None and (
        match := re.search(
            r"([1-4])(?:st|nd|rd|th) Quarter (\d{4})", edition.label, re.I
        )
    ):
        reference = date(int(match[2]), 3 * int(match[1]) - 2, 1).isoformat()
    if reference is None:
        raise ValueError("No matching BEA GDP release period")
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        table = workbook["T10106-Q"].values
        title, unit, span, author, published, _, _, columns = [
            next(table) for _ in range(8)
        ]
        if (
            title[0] != "Table 1.1.6. Real Gross Domestic Product, Chained Dollars"
            or author[0] != "Bureau of Economic Analysis"
            or columns[0] != "Line"
        ):
            raise ValueError("Unexpected BEA NIPA GDP table")
        unit_match = re.fullmatch(
            r"\[(Millions|Billions) of chained \((\d{4})\) dollars\] Seasonally adjusted at annual rates",
            str(unit[0]),
        )
        day = re.fullmatch(rf"Data published ({LONG_DATE})", str(published[0]))
        end = re.fullmatch(
            r"Quarterly data from \d{4}Q[1-4] to (\d{4})Q([1-4])", str(span[0])
        )
        if not unit_match or not day or english_day(day[1]) != edition.day:
            raise ValueError(
                "BEA NIPA table has no matching published edition date or basis"
            )
        expected_end = f"{end[1]}-{3 * int(end[2]) - 2:02d}-01" if end else None
        if expected_end != reference:
            raise ValueError(
                "BEA NIPA table does not cover the edition reference quarter"
            )
        divisor = Decimal(1000) if unit_match[1] == "Millions" else Decimal(1)
        basis = f"Billions of chained ({unit_match[2]}) dollars"
        is_advance = "advance estimate" in edition.label.lower()
        readings = []
        has_reference = False
        for line, _, tag, *values in table:
            if (str(line).strip(), tag) != ("1", "A191RX"):
                continue
            for label, value in zip(columns[3:], values):
                if not isinstance(value, (int, float)):
                    continue
                match = re.fullmatch(r"(\d{4})Q([1-4])", str(label))
                if not match:
                    raise ValueError("Invalid BEA NIPA observation quarter")
                period = f"{match[1]}-{3 * int(match[2]) - 2:02d}-01"
                if period > reference:
                    raise ValueError(
                        "BEA NIPA observation follows the edition reference quarter"
                    )
                if period == reference:
                    has_reference = True
                readings.append(
                    Reading(
                        "GDPC1",
                        period,
                        str(Decimal(str(value)) / divisor),
                        basis,
                        "NIPA real GDP, seasonally adjusted annual rate",
                        period == reference and is_advance,
                    )
                )
        if not has_reference:
            raise ValueError("BEA NIPA archive lacks reference real GDP level")
        # A dated workbook establishes the day; the workbook does not state its release time.
        return Edition(edition.label, edition.day, tuple(readings))
    finally:
        workbook.close()
