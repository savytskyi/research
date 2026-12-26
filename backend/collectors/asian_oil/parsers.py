"""Deterministic parsers for public PPAC reports, METI/e-Stat and NBS releases."""

import calendar
from io import BytesIO
import re

from backend.collectors.asian_oil.evidence import record

MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
MONTHS["sept"] = 9
MONTH_PATTERN = "|".join(sorted(MONTHS, key=len, reverse=True))
NUMBER = r"([\d,]+(?:\.\d+)?)"


def month_period(text):
    match = re.search(r"\b(" + MONTH_PATTERN + r")\s+(20\d{2})\b", text, re.I)
    if not match:
        raise ValueError("Report month/year missing")
    return f"{int(match[2]):04d}-{MONTHS[match[1].lower()]:02d}"


def pdf_text(content):
    from pypdf import PdfReader

    if not content.startswith(b"%PDF-"):
        raise ValueError("Expected public PDF, received HTML/login/error")
    return "\n".join(
        page.extract_text(extraction_mode="layout")
        for page in PdfReader(BytesIO(content)).pages
    )


def ppac_demand_text(text):
    text = re.sub(
        r"\b(" + MONTH_PATTERN + r"),\s*(20\d{2})", r"\1 \2", text, flags=re.I
    )
    text = re.sub(r"(?<=\d)[^\S\n]+,(?=\d)", ",", text)
    period = month_period(text)
    # Restrict extraction to the explicitly dated summary, before detailed pages.
    flat = re.sub(r"\s+", " ", text)
    # PDF positioning can split a decimal token (e.g. "19. 92 MMT").
    flat = re.sub(r"(?<=\d)\.\s+(?=\d)", ".", flat)
    for name in calendar.month_name[1:]:
        flat = re.sub(r"\b" + r"\s*".join(name) + r"\b", name, flat, flags=re.I)
    flat = re.sub(r"\b(20\d)\s+(\d)\b", r"\1\2", flat)
    month_name = calendar.month_name[int(period[5:])]
    dated = (
        rf"(?:{month_name}|{calendar.month_abbr[int(period[5:])]}|"
        + ("Sept" if period[5:] == "09" else month_name)
        + rf")\s+{period[:4]}"
    )
    amount = NUMBER + r"\s*(MMT|TMT|million metric tonnes\s*\(MMT\))"
    patterns = {
        "total_petroleum_products": r"(?:The )?consumption of petroleum products",
        "gasoline": r"MS\s*\(Petrol\)\s*consumption",
        "diesel_gasoil": r"HSD\s*\(Diesel\)\s*consumption",
        "jet_kerosene": r"ATF\s+consumption",
        "lpg": r"LPG\s+consumption",
    }
    rows = []
    omitted = []
    for product, label in patterns.items():
        # Do not infer prior-year or cumulative values from adjacent sentences.
        match = re.search(
            label
            + rf"[^.{{}}]{{0,80}}?{dated}\s+(?:with\s+a\s+volume\s+of|was)\s+"
            + amount,
            flat,
            re.I,
        )
        if not match and product == "total_petroleum_products":
            match = re.search(
                r"In\s+"
                + dated
                + r",\s+India[’']s petroleum product consumption (?:rose to|reached)\s+"
                + amount,
                flat,
                re.I,
            )
        if not match and product in ("gasoline", "jet_kerosene"):
            alternate = (
                r"Petrol\s*\(MS\)"
                if product == "gasoline"
                else r"ATF(?:\s*\(Aviation Turbine Fuel\))?"
            )
            match = re.search(
                alternate + r"\s+consumption\s+for\s+" + dated + r"\s+was\s+" + amount,
                flat,
                re.I,
            )
        if not match:
            if product in ("lpg",):
                continue
            omitted.append(
                f"consumption {product}: no explicitly dated absolute monthly narrative"
            )
            continue
        rows.append(
            record(
                "PPAC",
                "IN",
                product,
                "consumption",
                period,
                float(match[1].replace(",", "")),
                "TMT" if match[2].upper() == "TMT" else "MMT",
                "PPAC industry consumption: oil-company final sales plus DGCIS direct private imports; rounded narrative amount.",
                scope="ppac:industry_consumption",
                status="provisional",
                precision="published narrative rounding",
            )
        )
    if not any(r["product"] == "total_petroleum_products" for r in rows):
        # Older performance reviews report an exact monthly total in the
        # three-category table, even when individual volumes occur only in charts.
        table = re.search(
            r"Table\s*-?\s*1[^\n]*Petroleum Products Consumption\s*\(Quantity in TMT\)",
            text,
            re.I,
        )
        if table:
            section = re.split(
                r"All\s+Products:",
                text[table.end() : table.end() + 2500],
                maxsplit=1,
                flags=re.I,
            )[0]
            header = re.split(r"\bSensitive\b", section, maxsplit=1, flags=re.I)[0]
            dates = re.findall(
                r"\b(" + MONTH_PATTERN + r")\s+(20\d{2})\b", header, re.I
            )
            expected = [
                (month_name, str(int(period[:4]) - 1)),
                (month_name, period[:4]),
            ]
            if len(dates) != 2:
                months = re.findall(r"\b(" + MONTH_PATTERN + r")\b-?", header, re.I)
                years = re.findall(r"\b20\d{2}\b", header)
                if len(months) == 2 and len(years) == 2:
                    dates = list(zip(months, years))
            if [(MONTHS[m.lower()], y) for m, y in dates[:2]] != [
                (MONTHS[m.lower()], y) for m, y in expected
            ]:
                raise ValueError("PPAC historical monthly table dates disagree")
            total = re.search(
                r"^\s*(?:Grand Total|Total)\s+(?:100\s*%?\s+)?"
                + NUMBER
                + r"\s+"
                + NUMBER,
                section,
                re.I | re.M,
            )
            parts = re.findall(
                r"^(?!\s*(?:Grand Total|Total)\b).*?[^\S\n]([\d.]+)[^\S\n]*%?[^\S\n]+"
                + NUMBER
                + r"[^\S\n]+"
                + NUMBER
                + r"[^\S\n]+[-\d.]+%?",
                section,
                re.M | re.I,
            )
            if (
                not total
                or len(parts) != 3
                or abs(sum(float(v[0]) for v in parts) - 100) > 0.2
            ):
                raise ValueError(
                    "PPAC historical three-category total layout unrecognized"
                )
            prior, current = (float(v.replace(",", "")) for v in total.groups())
            if any(
                abs(sum(float(v[i + 1].replace(",", "")) for v in parts) - t) > 2
                for i, t in enumerate((prior, current))
            ):
                raise ValueError("PPAC historical category totals do not reconcile")
            rows.append(
                record(
                    "PPAC",
                    "IN",
                    "total_petroleum_products",
                    "consumption",
                    period,
                    current,
                    "TMT",
                    "PPAC industry consumption from the monthly three-category total table; oil-company sales plus estimated direct private imports. Product chart quantities are excluded.",
                    scope="ppac:industry_consumption",
                    status="provisional",
                    native_layout="historical_three_category_table",
                    previous_year_total_TMT=prior,
                )
            )
            omitted = [
                issue for issue in omitted if "total_petroleum_products:" not in issue
            ]
    if not rows:
        raise ValueError(
            "PPAC absolute monthly consumption quantities unavailable in supported text tables/narrative; charts require separate validation"
        )
    if omitted:
        for row in rows:
            row["omitted_metrics"] = omitted
    return rows


def ppac_supply_text(text, *, quarantine=None):
    period = month_period(text)
    flat = re.sub(r"\s+", " ", text)
    dated = calendar.month_name[int(period[5:])] + r"\s+" + period[:4]
    flat = re.sub(r"\b(20\d)\s+(\d)\b", r"\1\2", flat)
    rows = []
    omitted = []
    for product, metric, pattern, definition in [
        (
            "crude_and_condensate",
            "production",
            r"Indigenous\s+crude\s+oil\s+and\s+condensate\s+production\s+during\s+",
            "Indigenous crude oil and condensate; PPAC rounded monthly narrative.",
        ),
        (
            "crude",
            "throughput",
            r"Total\s+Crude\s+oil\s+processed\s+during\s+",
            "Crude processed by Indian PSU/JV/private refineries; rounded monthly narrative; not imports or consumption.",
        ),
    ]:
        m = re.search(pattern + dated + r"\s+was\s+" + NUMBER + r"\s*MMT", flat, re.I)
        if not m:
            omitted.append(f"{metric}: no explicitly dated absolute monthly highlight")
            continue
        rows.append(
            record(
                "PPAC",
                "IN",
                product,
                metric,
                period,
                float(m[1].replace(",", "")),
                "MMT",
                definition,
                status="provisional",
                precision="published narrative rounding",
            )
        )
    # Tables have current month first and fiscal-year cumulative second. Never use YTD.
    tables = [
        (
            r"Table\s*-?\s*3\s*[;:]?\s*Import of Crude oil",
            "imports",
            {"Crude Oil": "crude"},
        ),
        (
            r"Table\s*-?\s*4\s*[;:]?\s*Import of Petroleum products",
            "imports",
            {
                "LPG": "lpg",
                "MS/ Petrol": "gasoline",
                "NAPHTHA": "naphtha",
                "ATF": "jet_kerosene",
                "HSD": "diesel_gasoil",
                "FUEL OIL": "fuel_oil",
                "TOTAL IMPORTS": "total_petroleum_products",
            },
        ),
        (
            r"Table\s*-?\s*5\s*[;:]?\s*Export of (?:major )?Petroleum products",
            "exports",
            {
                "LPG": "lpg",
                "MS": "gasoline",
                "Naphtha": "naphtha",
                "ATF": "jet_kerosene",
                "HSD": "diesel_gasoil",
                "FUEL OIL": "fuel_oil",
                "TOTAL EXPORTS?": "total_petroleum_products",
            },
        ),
    ]
    combined_heading = r"Table\s*-?\s*2\s*[;:]?\s*Import\s+of\s+Crude\s+oil\s+and\s+Petroleum\s+Products"
    if re.search(combined_heading, text, re.I):
        imports = {
            "Crude oil": "crude",
            **tables[1][2],
            "TOTAL": "total_petroleum_products",
        }
        imports.pop("TOTAL IMPORTS")
        tables = [
            (combined_heading, "imports", imports),
            (
                r"Table\s*-?\s*3\s*[;:]?\s*Export of major petroleum products",
                "exports",
                {**tables[2][2], "PRODUCT EXPORT": "total_petroleum_products"},
            ),
        ]
    if not any(r["metric"] == "throughput" for r in rows):
        hit = re.search(
            r"The\s+total\s+crude\s+oil\s+processed\s+by\s+Indian\s+refineries\s+was\s+"
            + NUMBER
            + r"\s*TMT\s+during\s+"
            + dated,
            flat,
            re.I,
        )
        if hit:
            rows.append(
                record(
                    "PPAC",
                    "IN",
                    "crude",
                    "throughput",
                    period,
                    float(hit[1].replace(",", "")),
                    "TMT",
                    "PPAC explicitly dated refinery crude processing, thousand tonnes; not imports or consumption.",
                    status="provisional",
                )
            )
            omitted = [x for x in omitted if not x.startswith("throughput:")]
    if not any(r["metric"] == "throughput" for r in rows):
        heading = re.search(
            r"Table\s*-?\s*1\s*[;:]?\s*High Sulphur crude oil processed as percentage of total crude oil processed",
            text,
            re.I,
        )
        if heading:
            section = text[heading.end() : heading.end() + 1800]
            fy = int(period[:4]) - (int(period[5:]) < 4)
            fiscal = lambda y: f"{y}-{str(y + 1)[-2:]}"
            years = re.findall(r"20\d{2}-\d{2}", section)
            # Current-month previous/current FY, then cumulative previous/current FY.
            expected = [fiscal(fy - 1), fiscal(fy)] * 2
            header = section.split("Qty. in MMT", 1)[0]
            hit = re.search(
                r"^\s*Total crude processed\s+"
                + NUMBER
                + r"\s+"
                + NUMBER
                + r"\s+"
                + NUMBER
                + r"\s+"
                + NUMBER
                + r"\s*$",
                section,
                re.M | re.I,
            )
            if (
                years == expected
                and re.search(
                    r"\b" + calendar.month_name[int(period[5:])] + r"\b", header, re.I
                )
                and "Qty. in MMT" in section
                and hit
            ):
                rows.append(
                    record(
                        "PPAC",
                        "IN",
                        "crude",
                        "throughput",
                        period,
                        float(hit[2].replace(",", "")),
                        "MMT",
                        "PPAC current-month total crude processed from the high/low sulphur table; second monthly column, separately validated from fiscal-year cumulative columns.",
                        status="provisional",
                        precision="published table rounding",
                    )
                )
                omitted = [x for x in omitted if not x.startswith("throughput:")]
    for heading, metric, products in tables:
        m = re.search(heading.replace(" ", r"\s+"), text, re.I)
        if not m:
            raise ValueError("PPAC trade table missing")
        section = text[m.end() : m.end() + 6000]
        section = re.sub(
            r"Thousand\s+Metric\s+Tonnes", "Thousand Metric Tonnes", section, flags=re.I
        )
        following = re.search(r"^\s*Table\s*-?\s*\d+\s*[:;]?", section, re.M | re.I)
        if following:
            section = section[: following.start()]
        if "Thousand Metric Tonnes" not in section[:700]:
            raise ValueError("PPAC trade table unit changed")
        # The title fixes the observation month; validate it in the column header too.
        header = section.split("Thousand Metric Tonnes", 1)[1][:600]
        try:
            column_period = month_period(header)
        except ValueError:
            month = calendar.month_name[int(period[5:])]
            monthly = re.search(r"\b" + month + r"\s*\(P\)", header, re.I)
            cumulative = re.search(
                r"April\s*[-–]\s*" + month + r"\s*\(P\)", header, re.I
            )
            if not monthly or not cumulative:
                omitted.append(
                    f"{metric}: trade header lacks a verifiable current-month date"
                )
                if quarantine is not None:
                    quarantine.append(
                        {
                            "reason": "Table header has no verifiable monthly date; fiscal-year-only columns are insufficient",
                            "cover_period": period,
                            "column_period": None,
                            "affected_products": list(products.values()),
                            "candidate_observations": [],
                            "table_text": section,
                        }
                    )
                continue
            column_period = period
        if column_period != period:
            omitted.append(f"{metric}: PPAC trade month mismatch (all listed products)")
            if quarantine is not None:
                candidates = []
                for label, product in products.items():
                    hit = re.search(
                        r"^\s*"
                        + (
                            r"TOTAL EXPORTS?"
                            if label == "TOTAL EXPORTS?"
                            else re.escape(label)
                        )
                        + r"[^\S\n]+"
                        + NUMBER
                        + r"[^\S\n]+"
                        + NUMBER
                        + r"[^\S\n]*$",
                        section,
                        re.M | re.I,
                    )
                    if hit:
                        candidates.append(
                            {
                                "product": product,
                                "metric": metric,
                                "original_value": float(hit[1].replace(",", "")),
                                "original_unit": "Thousand Metric Tonnes",
                                "period": None,
                            }
                        )
                quarantine.append(
                    {
                        "reason": "Cover date conflicts with export-column date; no official correction verified",
                        "cover_period": period,
                        "column_period": column_period,
                        "affected_products": list(products.values()),
                        "candidate_observations": candidates,
                        "table_text": section,
                    }
                )
            continue
        # April starts the Indian fiscal year: these reports publish one
        # current-month column instead of repeating the identical YTD amount.
        # Accept that layout only for April, with no cumulative header present.
        single_column = period.endswith("-04") and not re.search(
            r"April\s*(?:to|[-–])|\bFY\b|cumulative", section[:900], re.I
        )
        trailing = "" if single_column else r"\s+" + NUMBER
        for label, product in products.items():
            hit = re.search(
                r"^\s*"
                + (r"TOTAL EXPORTS?" if label == "TOTAL EXPORTS?" else re.escape(label))
                + r"[^\S\n]+"
                + NUMBER
                + trailing
                + r"[^\S\n]*$",
                section,
                re.M | re.I,
            )
            if hit:
                rows.append(
                    record(
                        "PPAC",
                        "IN",
                        product,
                        metric,
                        period,
                        float(hit[1].replace(",", "")),
                        "Thousand Metric Tonnes",
                        "PPAC oil-company/DGCIS monthly trade; private imports may be prorated. Fiscal-year cumulative column excluded.",
                        scope="ppac:trade",
                        status="provisional",
                    )
                )
        if not any(
            r["metric"] == metric
            and r["product"]
            == ("crude" if "crude" in products.values() else "gasoline")
            for r in rows
        ):
            raise ValueError("PPAC trade table rows unrecognized")
    if omitted:
        for row in rows:
            row["omitted_metrics"] = omitted
    return rows


def nbs(content):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(content, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    combined = bool(re.search("January to February|First Two Months", title, re.I))
    if combined:
        year = re.search(r"20\d{2}", title)
        if not year:
            raise ValueError("NBS year missing")
        period = year[0] + "-02"
    elif re.search(r"First Half Year", title, re.I):
        # The release contains separately dated June observations as well as
        # half-year totals. Only the explicit In June clauses are selected below.
        year = re.search(r"20\d{2}", title)
        if not year:
            raise ValueError("NBS year missing")
        period = year[0] + "-06"
    else:
        period = month_period(re.sub(r"\bof\s+(?=20\d{2})", "", title, flags=re.I))
    paragraphs = [
        re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
        for p in soup.find_all("p")
    ]
    rows = []
    for metric, label in [
        (
            "production",
            r"(?:crude (?:petroleum )?oil (?:production|output)|production of crude (?:petroleum )?oil)",
        ),
        (
            "throughput",
            r"(?:processing of crude oil|processing volume of crude oil|crude (?:oil )?processing volume|output of crude oil processed|crude oil processed)",
        ),
    ]:
        candidates = []
        for p in paragraphs:
            # One HTML paragraph can contain both the monthly and YTD sentences.
            # Restrict each match to its explicitly dated sentence, preserving
            # decimal tokens and never carrying a month anchor into cumulative text.
            for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", p):
                anchor = (
                    "From January to February"
                    if combined
                    else r"\bIn\s+" + calendar.month_name[int(period[5:])] + r"\b"
                )
                anchored = re.search(anchor, sentence, re.I)
                if not anchored:
                    continue
                sentence = sentence[anchored.start() :]
                # Semicolon-separated clauses can report a different month.
                sentence = re.split(
                    r"\bIn\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\b",
                    sentence[anchored.end() - anchored.start() :],
                    maxsplit=1,
                    flags=re.I,
                )[0]
                sentence = (
                    re.split(r"\bFrom January\b", sentence, flags=re.I)[0]
                    if not combined
                    else sentence
                )
                m = re.search(
                    label
                    + r".*?\b(?:was|reached|stood at|totaled|amounted to)\s+"
                    + NUMBER
                    + r"\s+million tons",
                    sentence,
                    re.I,
                )
                if not m:
                    verb = "produced" if metric == "production" else "processed"
                    m = re.search(
                        NUMBER
                        + r"\s+million tons of crude (?:petroleum )?oil were "
                        + verb,
                        sentence,
                        re.I,
                    )
                if m:
                    candidates.append((sentence, m))
        if not candidates:
            # Older releases may put the processing quantity in the next sentence
            # of the explicitly dated paragraph. Never cross a YTD/year anchor.
            verb = "produced" if metric == "production" else "processed"
            pattern = (
                NUMBER
                + r"\s+million tons of crude (?:petroleum )?oil (?:were|was) "
                + verb
            )
            if metric == "throughput":
                pattern = (
                    "(?:"
                    + pattern
                    + r"|(?:crude (?:petroleum )?oil processed|processing crude oil) (?:was|reached|amounted to)\s+"
                    + NUMBER
                    + r"\s+million tons)"
                )
            if metric == "production":
                pattern = (
                    r"(?:it produced\s+"
                    + NUMBER
                    + r"\s+million tons of crude (?:petroleum )?oil|"
                    + pattern
                    + ")"
                )
            for paragraph in paragraphs:
                anchor = (
                    "From January to February"
                    if combined
                    else r"\bIn\s+" + calendar.month_name[int(period[5:])] + r"\b"
                )
                anchored = re.search(anchor, paragraph, re.I)
                if not anchored:
                    continue
                segment = re.split(
                    r"(?:^|(?<=[.!?;])\s+)In 20\d{2}\b"
                    if combined
                    else r"(?:^|(?<=[.!?;])\s+)(?:From January|In 20\d{2}|In the first (?:quarter|half|[a-z]+ months))\b",
                    paragraph[anchored.end() :],
                    maxsplit=1,
                    flags=re.I,
                )[0]
                for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", segment):
                    m = re.search(pattern, sentence, re.I)
                    if m:
                        # Production alternation has two captures; normalize the
                        # match to the selected numeric phrase for existing logic.
                        number = next(g for g in m.groups() if g is not None)
                        normalized = re.search(NUMBER, number)
                        candidates.append((sentence, normalized))
        if (
            not candidates
            and metric == "throughput"
            and rows
            and re.search(r"processing capacity", soup.get_text(" ", strip=True), re.I)
        ):
            rows[0]["omitted_metrics"] = [
                "throughput: release labels the quantity processing capacity; not relabelled as refinery runs"
            ]
            continue
        if len(candidates) != 1:
            raise ValueError(f"NBS monthly value ambiguous/missing: {metric}")
        p, m = candidates[0]
        # Comparable-scope YoY is distinct from a change in the growth rate
        # versus last month. Require an explicit annual-comparison marker.
        annual = r"(?:year[ -]on[ -]year|year on year)"
        direction = r"(?:increase|decrease|up|down|growth)\s+(?:of |by )?"
        growth = re.search(
            annual + r"\s+" + direction + NUMBER + r"\s*(?:%|percent)", p, re.I
        )
        if not growth:
            growth = re.search(
                direction + NUMBER + r"\s*(?:%|percent)\s+" + annual, p, re.I
            )
        published_growth = None
        if growth:
            published_growth = float(growth[1].replace(",", "")) * (
                -1 if re.search(r"(?:decrease|down)", growth[0], re.I) else 1
            )
        row = record(
            "NBS",
            "CN",
            "crude",
            metric,
            period,
            float(m[1].replace(",", "")),
            "million tons",
            "NBS enterprises above designated size (annual main business revenue >= RMB 20 million); production and processing are separate. Published YoY uses comparable enterprise coverage.",
            scope="nbs:designated_size",
            published_yoy_pct=published_growth,
            native_period_text=p,
            period_kind="jan_feb_combined" if combined else "month",
        )
        if combined:
            row["period_start"] = period[:4] + "-01-01"
        rows.append(row)
    imported = []
    for paragraph in paragraphs:
        anchor = (
            "From January to February"
            if combined
            else r"\bIn\s+" + calendar.month_name[int(period[5:])] + r"\b"
        )
        for segment in re.split(
            r"(?=\b(?:In (?:January|February|March|April|May|June|July|August|September|October|November|December)|From January|In 20\d{2}|In the first (?:quarter|half|[a-z]+ months))\b)",
            paragraph,
            flags=re.I,
        ):
            if not re.search(anchor, segment, re.I):
                continue
            for pattern in (
                r"(?:import of crude (?:petroleum )?oil|crude (?:petroleum )?oil imports)\s+(?:was|were|reached|stood at|totaled|amounted to)\s+"
                + NUMBER
                + r"\s+million tons",
                NUMBER
                + r"\s+million tons of crude (?:petroleum )?oil (?:was|were) imported",
            ):
                imported.extend(
                    (segment, m[1]) for m in re.finditer(pattern, segment, re.I)
                )
    imported = list(dict.fromkeys(imported))
    if len(imported) > 1:
        raise ValueError("NBS monthly crude imports ambiguous")
    if imported:
        sentence, value = imported[0]
        row = record(
            "NBS",
            "CN",
            "crude",
            "imports",
            period,
            float(value.replace(",", "")),
            "million tons",
            "Crude petroleum oil imports reported in the NBS energy-production release; customs trade, distinct from enterprise production, refinery intake and consumption.",
            scope="nbs:reported_crude_imports",
            native_period_text=sentence,
            period_kind="jan_feb_combined" if combined else "month",
        )
        if combined:
            row["period_start"] = period[:4] + "-01-01"
        rows.append(row)
    return rows


def nbs_verified(content, chinese, evidence):
    """Only reinterpret mistranslated capacity with matching official Chinese volume."""
    from bs4 import BeautifulSoup

    english = BeautifulSoup(content, "html.parser")
    cn = BeautifulSoup(chinese, "html.parser")
    period = month_period(
        re.sub(r"\bof\b", " ", english.title.get_text(" ", strip=True), flags=re.I)
    )
    year, month = map(int, period.split("-"))
    title = cn.title.get_text(" ", strip=True) if cn.title else ""
    if not re.search(rf"{year}年{month}月份能源生产情况", title):
        raise ValueError("NBS Chinese corroboration date mismatch")
    text = re.sub(r"\s+", "", cn.get_text(" ", strip=True))
    matches = sorted(
        set(
            re.findall(
                rf"(?<![\d—–-]){month}月份[，,][^。]{{0,200}}?(?:规上工业原油加工量|加工原油)([\d.]+)万吨",
                text,
            )
        )
    )
    if len(matches) != 1:
        raise ValueError("NBS Chinese processing volume ambiguous")
    volume = float(matches[0]) / 100
    sentence = next(
        (
            p.get_text(" ", strip=True)
            for p in english.find_all("p")
            if re.search(
                r"In\s+" + calendar.month_name[month] + r"\b", p.get_text(), re.I
            )
            and "processing capacity" in p.get_text().lower()
        ),
        "",
    )
    values = re.findall(
        r"(?:crude (?:petroleum )?oil processing(?: capacity)?|processing capacity of crude oil)(?: of industrial enterprises above the designated size)?\s+(?:was|reached|stood at|amounted to|totaled)\s+([\d.]+)\s+million tons",
        sentence,
        re.I,
    )
    if len(values) != 1 or abs(float(values[0]) - volume) > 0.00001:
        raise ValueError("NBS bilingual processing quantities disagree")
    rewritten = content.replace(b"processing capacity", b"processing volume").replace(
        b"Processing capacity", b"Processing volume"
    )
    rewritten = rewritten.replace(
        b"crude oil processing was", b"crude oil processing volume was"
    ).replace(b"processing volume of crude oil was", b"crude oil processing volume was")
    rows = nbs(rewritten)
    for row in rows:
        if row["metric"] == "throughput":
            row.update(
                original_english_terminology=next(
                    term
                    for term in (
                        "processing capacity of crude oil",
                        "crude oil processing capacity",
                        "crude oil processing",
                    )
                    if term in sentence.lower()
                ),
                original_chinese_terminology="原油加工量"
                if "规上工业原油加工量" in text
                else "加工原油",
                chinese_original_value=float(matches[0]),
                chinese_original_unit="万吨",
                definition_evidence=evidence,
                native_period_text=sentence,
                definition=row["definition"]
                + " Official Chinese 原油加工量 confirms actual crude processing volume, not nameplate capacity; bilingual quantities agree.",
            )
    return rows


def japan(content):
    from openpyxl import load_workbook

    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    if "(1)" in workbook.sheetnames:
        try:
            return japan_transitional(workbook)
        finally:
            workbook.close()
    if "(1)～(3)" in workbook.sheetnames:
        try:
            return japan_historical(workbook)
        finally:
            workbook.close()
    rows = []

    def sheet(suffix, required):
        found = [s for s in workbook if s.title.endswith(suffix)]
        if len(found) != 1:
            raise ValueError("METI machine-readable sheet missing: " + suffix)
        values = list(found[0].values)
        headers = list(values[3])
        if any(x not in headers for x in required):
            raise ValueError("METI headers changed: " + suffix)
        return headers, values[4:]

    def number(v):
        if v in (None, "", "X", "x", "…", "...", "-", "－"):
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"METI unsupported value {v!r}")
        return float(v)

    def period(v):
        v = str(v).strip()
        if not re.fullmatch(r"20\d{4}", v):
            raise ValueError("METI data month changed")
        return v[:4] + "-" + v[4:]

    h, values = sheet("_1", ["データ年月", "地域コード", "国コード", "輸入量（kl）"])
    for r in values:
        d = dict(zip(h, r))
        if str(d["地域コード"]).strip() == "00" and not d["国コード"]:
            rows.append(
                record(
                    "METI",
                    "JP",
                    "crude",
                    "imports",
                    period(d["データ年月"]),
                    number(d["輸入量（kl）"]),
                    "kl",
                    "METI/e-Stat total crude imports; regional, country and crude-grade detail excluded.",
                    scope="meti:crude_imports",
                )
            )
    h, values = sheet(
        "_2", ["区分", "データ年月", "消費（原油処理）量（kl）", "月末在庫量（kl）"]
    )
    for r in values:
        d = dict(zip(h, r))
        if str(d["区分"]).strip() == "04":
            rows.append(
                record(
                    "METI",
                    "JP",
                    "crude",
                    "throughput",
                    period(d["データ年月"]),
                    number(d["消費（原油処理）量（kl）"]),
                    "kl",
                    "Crude processing by refiners (精製業者); not imports or final consumption.",
                    scope="meti:refiners",
                )
            )
    columns = {
        "燃料油計（kl）": (
            "total_petroleum_products",
            "Fuel-oil total; excludes non-fuel products",
        ),
        "ガソリン量（kl）": ("gasoline", "Gasoline"),
        "ナフサ量（kl）": ("naphtha", "Naphtha"),
        "ジェット燃料油量（kl）": ("jet_kerosene", "Jet fuel oil"),
        "灯油量（kl）": ("other_kerosene", "Kerosene"),
        "軽油量（kl）": ("diesel_gasoil", "Gas oil / diesel"),
        "重油計（kl）": ("fuel_oil", "Heavy fuel oil total"),
    }
    h, values = sheet("_3", ["データ年月", "区分", "区分名", *columns])
    selected = {
        "11": ("production", "生産"),
        "12": ("imports", "輸入"),
        "31": ("exports", "輸出"),
        "55": ("consumption", "国内向販売"),
        "53": ("stocks", "月末在庫合計"),
    }
    for r in values:
        d = dict(zip(h, r))
        code = str(d["区分"]).strip()
        if code not in selected:
            continue
        metric, label = selected[code]
        refinery_only = code == "11" and d["区分名"] == "生産(製油所)"
        if d["区分名"] != label and not refinery_only:
            raise ValueError("METI flow code/label mismatch")
        label = d["区分名"]
        for col, (product, name) in columns.items():
            rows.append(
                record(
                    "METI",
                    "JP",
                    product,
                    metric,
                    period(d["データ年月"]),
                    number(d[col]),
                    "kl",
                    f"METI petroleum survey {name}: {label}. Domestic sales are a demand proxy, not final consumption. Closing product stocks cover refiners and manufacturers/importers.",
                    scope="meti:refinery_product_production"
                    if refinery_only
                    else "meti:product_supply_demand",
                    native_flow=code,
                    native_product=col,
                    demand_proxy=metric == "consumption",
                )
            )
    h, values = sheet("_9", ["データ年月", "生産量（kl）", "在庫総量（kl）"])
    for r in values:
        d = dict(zip(h, r))
        for field, metric in [
            ("生産量（kl）", "production"),
            ("在庫総量（kl）", "stocks"),
        ]:
            rows.append(
                record(
                    "METI",
                    "JP",
                    "crude",
                    metric,
                    period(d["データ年月"]),
                    number(d[field]),
                    "kl",
                    "METI crude production / total surveyed crude inventory including domestic crude held by extraction companies; not a claim of all strategic reserves.",
                    scope="meti:crude_survey",
                )
            )
    workbook.close()
    if not rows:
        raise ValueError("Empty METI workbook")
    return rows


def japan_transitional(workbook):
    """2020/21 e-Stat time-code layout; annual/fiscal/quarter rows excluded."""
    rows = []
    blocks = [
        (
            "(1)",
            "crude",
            [
                (3, "production", "meti:crude_survey"),
                (4, "imports", "meti:crude_imports"),
                (6, "throughput", "meti:refiners"),
                (12, "stocks", "meti:crude_survey"),
            ],
        )
    ]
    for sheet, product in [
        ("(3)", "total_petroleum_products"),
        ("(4)", "gasoline"),
        ("(5)", "naphtha"),
        ("(6)", "jet_kerosene"),
        ("(7)", "other_kerosene"),
        ("(8)", "diesel_gasoil"),
        ("(9)", "fuel_oil"),
    ]:
        blocks.append(
            (
                sheet,
                product,
                [
                    (
                        i,
                        m,
                        "meti:historical_product_production"
                        if m == "production"
                        else "meti:product_supply_demand",
                    )
                    for i, m in zip(
                        range(3, 8),
                        ("production", "imports", "consumption", "exports", "stocks"),
                    )
                ],
            )
        )
    for sheet, product, fields in blocks:
        if sheet not in workbook.sheetnames:
            raise ValueError("METI transitional sheet missing")
        data = list(workbook[sheet].values)
        if data[3][2] != "Year,Quarter and Month" or any(
            data[7][col] != "kl" for col, _, _ in fields
        ):
            raise ValueError("METI transitional headers/units changed")
        labels = (
            {3: "生産", 4: "輸入", 6: "精製業者", 12: "在庫合計"}
            if product == "crude"
            else {3: "生産", 4: "輸入", 5: "国内向販売", 6: "輸出", 7: "在庫合計"}
        )
        if any(str(data[3][col]).strip() != label for col, label in labels.items()):
            raise ValueError("METI transitional flow columns changed")
        for line in data[8:]:
            # English month label and explicit year provide a second date check.
            label = str(line[2] or "").strip()
            m = re.fullmatch(r"([A-Za-z]+)\.\s*(20\d{2})", label)
            if not m:
                continue
            month = next(
                (
                    i
                    for i in range(1, 13)
                    if calendar.month_abbr[i].lower() == m[1].lower()
                ),
                None,
            )
            if not month:
                raise ValueError("METI transitional month changed")
            period = f"{m[2]}-{month:02d}"
            if str(line[0]) != f"{m[2]}00{month:02d}{month:02d}":
                raise ValueError("METI transitional time code disagrees with month")
            for col, metric, scope in fields:
                value = line[col]
                if value in (None, "", "X", "x", "***", "-", "－"):
                    value = None
                elif isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("METI transitional quantity changed")
                rows.append(
                    record(
                        "METI",
                        "JP",
                        product,
                        metric,
                        period,
                        value,
                        "kl",
                        "METI petroleum supply/demand historical table. Domestic sales are a demand proxy; refinery input excludes lubricant manufacturers. Product production retains historical table scope.",
                        scope=scope,
                        demand_proxy=metric == "consumption",
                        native_layout="transitional_timecode",
                        native_period_text=label,
                        native_time_code=str(line[0]),
                    )
                )
    if not rows:
        raise ValueError("METI transitional monthly rows missing")
    return rows


def japan_historical(workbook):
    """Bilingual presentation tables: monthly rows only, never CY/FY/quarters."""
    rows = []

    def block(sheet, start, end, date_col, fields, checks):
        values = list(workbook[sheet].values)
        # December 2015 omits blank presentation rows. Locate the nearby
        # official unit/header band rather than shifting numeric column meanings.
        candidates = []
        for index in range(max(0, start - 5), min(len(values), start + 6)):
            band = " ".join(
                str(v) for r in values[index : index + 9] for v in r if v is not None
            )
            if any("Unit：kl" in str(v) for v in values[index]) and all(
                t in band for t in checks
            ):
                candidates.append(index)
        if not candidates:
            raise ValueError("METI historical header changed")
        start = min(candidates, key=lambda i: abs(i - start))
        year = None
        last_month = None
        seen = set()
        for r in values[start + 9 : end]:
            label = str(r[date_col] or "").strip()
            match = re.fullmatch(
                r"(Jan\.?|Feb\.?|Mar\.?|Apr\.?|May|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Oct\.?|Nov\.?|Dec\.?)\s*(20\d{2})?",
                label,
                re.I,
            )
            if not match:
                continue
            month = MONTHS[match[1].rstrip(".").lower()]
            if match[2]:
                year = int(match[2])
            elif year is None or (last_month is not None and month <= last_month):
                raise ValueError("METI historical month has no explicit year")
            last_month = month
            period = f"{year:04d}-{month:02d}"
            if period in seen:
                raise ValueError("Duplicate historical month")
            seen.add(period)
            for col, product, metric, scope, definition in fields:
                value = r[col]
                if value in (None, "", "X", "x", "-", "－", "…"):
                    value = None
                elif isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("METI historical value changed")
                rows.append(
                    record(
                        "METI",
                        "JP",
                        product,
                        metric,
                        period,
                        value,
                        "kl",
                        definition,
                        scope=scope,
                        demand_proxy=metric == "consumption",
                        native_layout="historical_bilingual",
                    )
                )
        if not seen:
            raise ValueError("METI historical monthly rows missing")

    block(
        "(1)～(3)",
        0,
        41,
        20,
        [
            (
                2,
                "crude",
                "production",
                "meti:crude_survey",
                "METI crude production, historical bilingual survey.",
            ),
            (
                3,
                "crude",
                "imports",
                "meti:crude_imports",
                "METI total crude imports, including non-refinery crude; not consumption.",
            ),
            (
                5,
                "crude",
                "throughput",
                "meti:refiners",
                "METI crude processing by refiners; lubricant manufacturers and others excluded.",
            ),
        ],
        ["Crude Oil", "Crude Oil Throughput", "Refiners"],
    )
    block(
        "(1)～(3)",
        41,
        85,
        19,
        [
            (
                3,
                "crude",
                "stocks",
                "meti:crude_survey",
                "METI total surveyed crude inventory, including extraction companies and oil terminals; not all strategic reserves.",
            )
        ],
        ["Inventory", "Oil Drilling Enterprises", "Petroleum Fuels"],
    )
    groups = [
        ("(1)～(3)", 41, 85, 19, 12, "total_petroleum_products", "Petroleum Fuels"),
        ("(4)～(7)", 0, 40, 18, 2, "gasoline", "Gasoline"),
        ("(4)～(7)", 0, 40, 18, 11, "jet_kerosene", "Jet Fuel"),
        ("(4)～(7)", 40, 80, 18, 2, "naphtha", "Naphtha"),
        ("(4)～(7)", 40, 80, 18, 11, "other_kerosene", "Kerosene"),
        ("(8)～(9)", 0, 40, 18, 2, "diesel_gasoil", "Gas Oil"),
        ("(8)～(9)", 40, 80, 18, 2, "fuel_oil", "Total Fuel Oil"),
    ]
    for sheet, start, end, date_col, base, product, label in groups:
        fields = []
        for offset, metric in enumerate(
            ("production", "imports", "consumption", "exports", "stocks")
        ):
            scope = (
                "meti:historical_product_production"
                if metric == "production"
                else "meti:product_supply_demand"
            )
            definition = f"METI historical petroleum survey {label}: {metric}. Domestic sales are a demand proxy; stocks cover production and sale sections. Petroleum fuels total excludes non-fuel products."
            fields.append((base + offset, product, metric, scope, definition))
        block(sheet, start, end, date_col, fields, [label, "Domestic", "Inventory"])
    return rows


def parse(kind, content, *, extraction_evidence=None, quarantine=None):
    if kind in ("paj", "knoc"):
        from backend.collectors.asian_oil.providers import paj, knoc

        return (paj if kind == "paj" else knoc)(content)
    if kind == "nbs":
        return nbs(content)
    if kind == "meti":
        return japan(content)
    text = pdf_text(content)
    if kind == "ppac_demand":
        if len(text.strip()) < 200:
            return ppac_scanned_demand(content, extraction_evidence=extraction_evidence)
        try:
            return ppac_demand_text(text)
        except ValueError as layout_error:
            # Column-flow text can interleave unrelated news into the monthly summary.
            from pypdf import PdfReader

            try:
                return ppac_demand_text(
                    "\n".join(
                        p.extract_text() for p in PdfReader(BytesIO(content)).pages
                    )
                )
            except ValueError as column_error:
                raise ValueError(
                    f"Layout extraction: {layout_error}; column-flow extraction: {column_error}"
                ) from column_error
    if kind == "ppac_supply":
        return ppac_supply_text(text, quarantine=quarantine)
    raise ValueError("Unknown Asian petroleum parser")


def ppac_scanned_demand(content, *, extraction_evidence=None):
    # Vision can drop a single table cell at the 2x render (March 2026 Total);
    # 4x recovers it. Every validation applies to whichever render is used.
    try:
        return _ppac_scanned_demand(content, 2, extraction_evidence)
    except ValueError as error:
        try:
            return _ppac_scanned_demand(content, 4, extraction_evidence)
        except ValueError:
            raise error from None


def _ppac_scanned_demand(content, render_scale, extraction_evidence):
    from backend.collectors.asian_oil.ocr import pages_ocr

    for page, words in pages_ocr(content, range(12), render_scale):
        text = " ".join(w["text"] for w in words)
        title = re.search(
            r"POL CONSUMPTION REPORT[-\s]+([A-Za-z]+)\s+(20\d{2})", text, re.I
        )
        if not title or "Quantity in TMT" not in text:
            continue
        period = month_period(" ".join(title.groups()))
        years = [
            w for w in words if w["text"] == period[:4] and w["confidence"] >= 0.95
        ]
        if len(years) != 1:
            raise ValueError("OCR monthly year column ambiguous")
        column = years[0]
        cx = column["x"] + column["width"] / 2
        if not 0.25 < cx < 0.6:
            raise ValueError("OCR monthly column outside supported layout")
        products = {
            "LPG": "lpg",
            "SKO": "other_kerosene",
            "HSD": "diesel_gasoil",
            "MS*": "gasoline",
            "Naphtha": "naphtha",
            "ATF": "jet_kerosene",
            "Bitumen": "petroleum_bitumen",
            "FO/LSHS": "fuel_oil",
            "Lubes+Greases": "lubricants",
            "LDO": "light_diesel_oil",
            "Pet.Coke": "petroleum_coke",
            "Others*": "other_products",
            "Total": "total_petroleum_products",
        }
        rows = []
        for label, product in products.items():
            labels = [
                w for w in words if "".join(w["text"].split()) == label and w["x"] < 0.3
            ]
            if len(labels) != 1:
                raise ValueError("OCR product row missing/ambiguous: " + label)
            cy = labels[0]["y"] + labels[0]["height"] / 2
            cells = [
                w
                for w in words
                if abs(w["y"] + w["height"] / 2 - cy) < 0.008
                and w["x"] <= cx <= w["x"] + w["width"]
                and re.fullmatch(r"[\d,]+", w["text"])
            ]
            if len(cells) != 1 or cells[0]["confidence"] < 0.95:
                raise ValueError("OCR quantity ambiguous/low confidence: " + label)
            rows.append(
                record(
                    "PPAC",
                    "IN",
                    product,
                    "consumption",
                    period,
                    float(cells[0]["text"].replace(",", "")),
                    "TMT",
                    "PPAC industry consumption: oil-company domestic sales plus direct private imports and SEZ domestic tariff sales; provisional current-month TMT column. Annual fiscal-year columns excluded.",
                    scope="ppac:industry_consumption",
                    status="provisional",
                    extraction="macos_vision_ocr",
                    ocr_page=page + 1,
                    ocr_confidence=cells[0]["confidence"],
                )
            )
        historical_check = None
        prior_columns = [
            w
            for w in words
            if w["text"] == str(int(period[:4]) - 1)
            and w["confidence"] >= 0.95
            and w["x"] < column["x"]
        ]
        if prior_columns:
            if len(prior_columns) != 1:
                raise ValueError("OCR previous-year column ambiguous")
            prior = prior_columns[0]
            px = prior["x"] + prior["width"] / 2
            prior_values = {}
            for label, product in products.items():
                label_word = next(
                    w
                    for w in words
                    if "".join(w["text"].split()) == label and w["x"] < 0.3
                )
                cy = label_word["y"] + label_word["height"] / 2
                cells = [
                    w
                    for w in words
                    if abs(w["y"] + w["height"] / 2 - cy) < 0.008
                    and w["x"] <= px <= w["x"] + w["width"]
                    and re.fullmatch(r"[\d,]+", w["text"])
                ]
                if len(cells) != 1 or cells[0]["confidence"] < 0.95:
                    raise ValueError(
                        "OCR previous-year quantity ambiguous/low confidence"
                    )
                prior_values[product] = float(cells[0]["text"].replace(",", ""))
            prior_total = prior_values["total_petroleum_products"]
            if (
                abs(
                    sum(
                        v
                        for k, v in prior_values.items()
                        if k != "total_petroleum_products"
                    )
                    - prior_total
                )
                > 2
            ):
                raise ValueError("OCR previous-year total does not reconcile")
            for row in rows:
                previous = prior_values[row["product"]]
                if previous > 0 and not 0.1 <= row["value"] / previous <= 10:
                    raise ValueError(
                        "OCR historical consistency outlier requires review"
                    )
            historical_check = {
                "period": str(int(period[:4]) - 1) + period[4:],
                "values": prior_values,
                "total": prior_total,
                "maximum_allowed_change_ratio": 10,
            }
        total = next(
            r["value"] for r in rows if r["product"] == "total_petroleum_products"
        )
        if (
            abs(
                sum(
                    r["value"]
                    for r in rows
                    if r["product"] != "total_petroleum_products"
                )
                - total
            )
            > 2
        ):
            raise ValueError("OCR product sum does not reconcile to reported total")
        if extraction_evidence is not None:
            import platform

            extraction_evidence.update(
                engine="macOS Vision VNRecognizeTextRequest",
                os_version=platform.mac_ver()[0],
                render_scale=render_scale,
                original_page=page + 1,
                lines=words,
                validation={
                    "minimum_numeric_confidence": 0.95,
                    "products": 12,
                    "reported_total": total,
                    "sum_of_products": sum(
                        r["value"]
                        for r in rows
                        if r["product"] != "total_petroleum_products"
                    ),
                    "rounding_tolerance_TMT": 2,
                    "period": period,
                    "original_unit": "TMT",
                    "previous_year_comparison": historical_check,
                },
            )
        return rows
    raise ValueError("Scanned PPAC current-month TMT table not found")
