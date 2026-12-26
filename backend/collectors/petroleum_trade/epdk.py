"""EPDK license-holder statistics, kept separate from customs merchandise flows."""

import io
import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, quote
from bs4 import BeautifulSoup
from pypdf import PdfReader
import openpyxl
from backend.collectors.petroleum_trade.normalize import record
from backend.collectors.petroleum_trade.normalize import number
from backend.common.common import atomic_write_json, utc_now
from pathlib import Path
from functools import cache
import json
from backend.common.paths import ROOT

from backend.common.data_providers import collection_url

BASE = "https://www.epdk.gov.tr"
INDEX = BASE + "/Detay/Icerik/3-0-104-1008/petrolaylik-sektor-raporu"
STATS = BASE + "/Detay/Icerik/3-0-168/resmi-istatistikleri"
MONTHS = [
    "Ocak",
    "Şubat",
    "Mart",
    "Nisan",
    "Mayıs",
    "Haziran",
    "Temmuz",
    "Ağustos",
    "Eylül",
    "Ekim",
    "Kasım",
    "Aralık",
]
PRODUCTS = {
    "Ham Petrol": "crude",
    "Benzin Türleri": "gasoline",
    "Motorin Türleri": "diesel_regulatory_blends",
    "Fuel Oil Türleri": "fuel_oil",
    "Havacılık Yakıtları": "aviation_fuels",
    "Denizcilik Yakıtları": "marine_fuels",
    "Gazyağı": "kerosene",
    "Diğer Ürünler": "other_regulatory_products",
    "Jet Yakıtı": "jet",
    "Uçak Benzini": "aviation_gasoline",
    "Motorin": "diesel",
    "Motorin (Biodizel İhtiva Eden)": "diesel_regulatory_blends",
    "Rafineri Ara Ürünleri": "refinery_feedstocks",
    "Kurşunsuz Benzin 95 Oktan": "gasoline",
    "Deniz Motorini": "marine_diesel",
    "Denizcilik Yakıtı": "marine_fuels",
    "Diğerleri": "other_regulatory_products",
    "Yüksek Kükürtlü Fuel Oil": "fuel_oil",
    "Özel bir işleme tabi tutulacak olanlar": "special_processing_products",
}
# Native group descriptions, including GTIP lines, are retained from each annex.
COUNTRIES = dict(
    zip(
        (
            "Rusya Federasyonu|Irak|Kazakistan|Mısır|A.B.D.|İtalya|Guyana|Norveç|Birleşik Arap "
            "Emirlikleri|Senegal|Angola|Libya|Yunanistan|Hindistan|Suudi Arabistan|Meksika|Brezilya|"
            "Hollanda|Umman|Fransa|Gabon|İngiltere|Azerbaycan|Türkmenistan|Polonya|İsviçre|Almanya|Togo|"
            "Lübnan|Cebelitarık|Türkiye|Katar|Bulgaristan|Romanya|Malta|Gürcistan|Güney Afrika "
            "Cumhuriyeti|Çin|İrlanda|Tunus|Özbekistan|Sırbistan|Çekya|Danimarka|Portekiz|Litvanya|"
            "İspanya|Afganistan|Cezayir|Karadağ|Singapur|Malezya|Moldova|Belçika|Kanada|Arnavutluk|"
            "Bahreyn|Kuveyt|Ürdün|Ukrayna|Kuzey Makedonya|Fas|İsveç|Avusturya|Venezuela|Şili|"
            "Hırvatistan|Sri Lanka|Gana|Moritanya|Letonya|Endonezya|Tacikistan|Slovakya|Namibya|Sudan|"
            "Japonya|Dominik Cumhuriyeti|Bahama|Slovenya|Suriye|Jamaika|Cibuti|Liberya|Güney Kore|"
            "İzlanda|Belize|Palau|Belarus|Hong Kong|Ruanda|Barbados|Panama|Avustralya|Maldivler|"
            "Bosna-Hersek|Macaristan|Marshall Adaları|Vanuatu|St.Vincent ve Grenadinler|Komor Adaları|"
            "Tanzanya|Sierra Leone|Kamerun|Nikaragua|Lüksemburg|St. Kitts ve Nevis|Estonya|Nijerya|İran"
        ).split("|"),
        (
            "RU IQ KZ EG US IT GY NO AE SN AO LY GR IN SA MX BR NL OM FR GA GB AZ TM PL CH DE TG LB GI "
            "TR QA BG RO MT GE ZA CN IE TN UZ RS CZ DK PT LT ES AF DZ ME SG MY MD BE CA AL BH KW JO UA "
            "MK MA SE AT VE CL HR LK GH MR LV ID TJ SK NA SD JP DO BS SI SY JM DJ LR KR IS BZ PW BY HK "
            "RW BB PA AU MV BA HU MH VU VC KM TZ SL CM NI LU KN EE NG IR"
        ).split(),
    )
)


@cache
def _country_aliases():
    _reference = ROOT / "config/epdk_countries.json"
    aliases = (
        json.loads(_reference.read_text())["countries"] if _reference.exists() else {}
    )
    aliases.update(COUNTRIES)
    aliases.update(
        {
            "Amerika Birleşik Devletleri": "US",
            "ABD": "US",
            "Çek Cumhuriyeti": "CZ",
            "Güney Afrika": "ZA",
            "Bahamalar": "BS",
            "Yeni Zelanda": "NZ",
            "Kenya": "KE",
        }
    )
    return aliases


def period(text):
    text = re.sub(r"\b(20)\s+(\d{2})\b", r"\1\2", text)
    text = text.replace("İ", "i").replace("ı", "i").casefold()
    year = re.search(r"\b(20\d{2})\b", text)
    matches = [
        (match.start(), i)
        for i, m in enumerate(MONTHS, 1)
        if (match := re.search(r"\b" + m.replace("ı", "i").casefold() + r"\b", text))
    ]
    month = min(matches)[1] if matches else None
    return f"{year[1]}-{month:02d}" if year and month else None


def report_period(text):
    # A dated monthly caption is preferable to cumulative summary comparisons.
    months = "|".join(MONTHS)
    cover = period(text[:150])
    if cover:
        return cover
    header = re.search(
        r"Petrol Piyasası Sektör Raporu\s*/\s*(" + months + r")\s+(20\d{2})", text, re.I
    )
    if header:
        return period(header[0])
    match = re.search(r"\b20\d{2}\s+(?:" + months + r")\s+Ay[ıi]\b", text, re.I)
    return period(match[0]) if match else period(text[:500])


def download_url(href):
    # '+' in encrypted document IDs is literal, never form-space encoding.
    url = urljoin(BASE, href)
    if not url.startswith(BASE + "/Detay/DownloadDocument?id="):
        raise ValueError("Unexpected EPDK download URL")
    return url.split("id=")[0] + "id=" + quote(url.split("id=", 1)[1], safe="")


def discover(content, stats):
    releases = {}
    for a in BeautifulSoup(stats, "html.parser").select("a[href]"):
        if "Genel Görünüm" not in a.get_text():
            continue
        li = a.find_parent("li")
        text = li.get_text(" ", strip=True) if li else ""
        p = period(text)
        if not p:
            continue
        stamps = re.findall(r"(\d{2})/(\d{2})/(20\d{2})", text)
        releases[p] = dict(
            published_at=f"{stamps[0][2]}-{stamps[0][1]}-{stamps[0][0]}"
            if stamps
            else None,
            revised_at=f"{stamps[-1][2]}-{stamps[-1][1]}-{stamps[-1][0]}"
            if len(stamps) > 1
            else None,
        )
    found = {}
    for a in BeautifulSoup(content, "html.parser").select(
        'a[href*="DownloadDocument"]'
    ):
        li = a.find_parent("li")
        title = li.find("a", attrs={"data-id": True}) if li else None
        p = period(title.get_text(" ", strip=True) if title else a.get("title", ""))
        if any(x in a.get("title", "") for x in ("İller", "Yurtiçi", "Bazında Teslim")):
            continue
        img = a.find("img")
        kind = (
            "annex"
            if img and "excel" in img.get("src", "")
            else "report"
            if img and any(x in img.get("src", "") for x in ("pdf", "word"))
            else None
        )
        if not p or not kind:
            continue
        # Earlier monthly reports already publish country exports. Modern
        # annexes supply the separate export country table.
        if kind == "annex" and p < "2026-01":
            continue
        found.setdefault(p, {})[kind] = download_url(a["href"])
    return [
        dict(
            id=f"epdk-{'pdf' if kind == 'report' else kind}-{p}",
            source="EPDK regulatory",
            period=p,
            kind=kind,
            url=url,
            **releases.get(p, dict(published_at=None, revised_at=None)),
        )
        for p, files in sorted(found.items(), reverse=True)
        for kind, url in files.items()
    ]


def observation(task, name, label, value, flow, definitions=None):
    fold = lambda v: v.replace("İ", "i").replace("ı", "i").casefold()
    aliases = {fold(k): v for k, v in _country_aliases().items()}
    from backend.markets.energy.countries import by_iso2

    partner = (
        "WORLD"
        if fold(name) in ("toplam", "genel toplam")
        else aliases.get(fold(name.rstrip("*").strip()), "TR-native:" + name)
    )
    r = record(
        "EPDK regulatory",
        "TR",
        partner,
        name,
        task["period"],
        "EPDK:" + label,
        PRODUCTS[label],
        flow,
        {"quantity": number(value)},
        {"quantity": "tonnes"},
        source_url=task["url"],
        published_at=task.get("published_at"),
        release_status="revisable",
        publication_basis="official first publication date",
        revised_at=task.get("revised_at"),
    )
    r.update(
        classification="EPDK regulatory groups",
        code_label=label,
        partner_basis="regulatory reported partner; origin basis unverified",
        partner_kind="total"
        if partner == "WORLD"
        else "excluded"
        if partner not in by_iso2() or partner == "TR"
        else "country",
        dataset_kind="regulatory",
        native_product_definitions=definitions or [],
    )
    r["reexports"] = (
        "regulatory exports may include bunker deliveries; no re-export increment added"
    )
    return r


def pdf(content, task, config=None):
    """Read positioned cells, preserving printed blanks. Never split shifted numeric text."""
    reader = PdfReader(io.BytesIO(content))
    rows = []
    for page in reader.pages:
        text = page.extract_text()
        if (
            "Ülkelere Göre İthalat" not in text
            or "Ham Petrol" not in text
            or "Pay (%)" not in text
        ):
            continue
        if period(text) != task["period"]:
            raise ValueError("EPDK PDF reporting month mismatch")
        # This schema is verified against the official monthly PDF table.
        headers = {}
        lines = defaultdict(list)

        def visit(t, cm, tm, font, size):
            t = t.strip()
            if not t:
                return
            x, y = tm[4], tm[5]
            for name in (
                "Ham Petrol",
                "Benzin",
                "Motorin",
                "Fuel Oil",
                "Havacılık",
                "Denizcilik",
                "Diğer Ürünler",
                "Toplam",
                "Pay (%)",
            ):
                if t == name:
                    headers.setdefault(name, (x, y))
            lines[round(y, 1)].append((x, t))

        page.extract_text(visitor_text=visit)
        labels = {
            "Ham Petrol": "Ham Petrol",
            "Benzin": "Benzin Türleri",
            "Motorin": "Motorin Türleri",
            "Fuel Oil": "Fuel Oil Türleri",
            "Havacılık": "Havacılık Yakıtları",
            "Denizcilik": "Denizcilik Yakıtları",
            "Diğer Ürünler": "Diğer Ürünler",
        }
        names = [n for n in labels if n in headers] + ["Toplam", "Pay (%)"]
        if (
            "Ham Petrol" not in headers
            or len(names) < 5
            or any(n not in headers for n in names)
        ):
            raise ValueError("EPDK PDF column schema unsupported")
        # Use header centres and midpoint boundaries; verify row and column totals.
        centres = [headers[n][0] + len(n) * 2.4 for n in names]
        bounds = [(a + b) / 2 for a, b in zip(centres, centres[1:])]
        title_y = headers["Ham Petrol"][1]
        parsed = []
        for y, cells in sorted(lines.items(), reverse=True):
            if y >= title_y:
                continue
            cells = sorted(cells)
            name = " ".join(t for x, t in cells if x < centres[0] - 45)
            if name.startswith(("Ham petrol", "Tablo", "Şekil")):
                continue
            nums = [None] * len(names)
            for x, t in cells:
                if re.fullmatch(r"\d[\d.]*,\d+|\d+", t) and x >= centres[0] - 45:
                    # Numeric text is right aligned. Its approximate centre compensates for width.
                    centre = x + len(t) * 2.3
                    col = sum(centre > b for b in bounds)
                    if nums[col] is not None:
                        raise ValueError("EPDK duplicate PDF cell")
                    nums[col] = float(t.replace(".", "").replace(",", "."))
            if nums[-2] is None:
                continue
            # Some months print the total row without its 'Toplam' label; only a 100% share qualifies.
            if not name:
                if nums[-1] != 100:
                    continue
                name = "Toplam"
            if abs(sum(v or 0 for v in nums[:-2]) - nums[-2]) > 0.1:
                raise ValueError("EPDK PDF row control mismatch")
            parsed.append((name, nums))
            for label, v in zip([labels[n] for n in names[:-2]], nums[:-2]):
                rows.append(observation(task, name, label, v, "imports"))
            if name == "Toplam":
                break
        if not parsed or parsed[-1][0] != "Toplam":
            raise ValueError("EPDK PDF total absent")
        for col in range(len(names) - 2):
            if (
                abs(
                    sum(n[col] or 0 for _, n in parsed[:-1]) - (parsed[-1][1][col] or 0)
                )
                > 0.2
            ):
                raise ValueError("EPDK PDF column control mismatch")
        return rows
    raise ValueError("EPDK monthly country import table unsupported or absent")


def annex(content, task, config=None):
    workbook = openpyxl.load_workbook(
        io.BytesIO(content), read_only=True, data_only=True
    )
    definitions = (
        [str(r[0]) for r in workbook["Açıklamalar"].values if r[0]]
        if "Açıklamalar" in workbook
        else []
    )
    rows = []
    for sheet in workbook:
        native = list(sheet.values)
        title = next(
            (
                str(x)
                for r in native[:6]
                for x in r
                if isinstance(x, str) and "Dönemi Ülkelere Göre Petrol İhracatı" in x
            ),
            None,
        )
        if not title:
            continue
        if period(title) != task["period"] or "Kümülatif" in title:
            raise ValueError("EPDK export monthly title mismatch")
        header = next((i for i, r in enumerate(native) if r[0] == "Ülke"), None)
        if header is None:
            raise ValueError("EPDK export country header absent")
        columns = [
            (i, str(v).strip())
            for i, v in enumerate(native[header])
            if str(v).strip() in PRODUCTS
        ]
        if not columns:
            raise ValueError("EPDK export product columns absent")
        for r in native[header + 1 :]:
            if not isinstance(r[0], str):
                continue
            for i, label in columns:
                rows.append(
                    observation(task, r[0], label, r[i], "exports", definitions)
                )
            if r[0] in ("Toplam", "Genel Toplam"):
                break
        if not rows or rows[-1]["partner_kind"] != "total":
            raise ValueError("EPDK export total absent")
    if not rows:
        raise ValueError("EPDK monthly country exports unsupported or absent")
    return rows


def table_pdf(content, task, config=None):
    """Read ruled monthly country tables, including detached totals and continuations."""
    import pdfplumber

    reader = PdfReader(io.BytesIO(content))
    rows = []
    pending = {}
    tariff_pending = {}
    tariff_flow = None
    # The first contents-table caption supplies the report month when the cover
    # is graphical. Do not match a prior-year comparison from the summary.
    cover = report_period("\n".join(p.extract_text() for p in reader.pages))
    if cover != task["period"]:
        raise ValueError("EPDK PDF reporting month mismatch")
    if task["period"] < "2015-01":
        from pypdf import PdfWriter

        writer = PdfWriter()
        for page in reader.pages:
            text = page.extract_text()
            if "Ülke" in text or (
                "Tablo" in text
                and (
                    "Toplam Petrol İthalatı" in text or "Toplam Petrol İhracatı" in text
                )
            ):
                page.rotate(90)
            writer.add_page(page)
        stream = io.BytesIO()
        writer.write(stream)
        content = stream.getvalue()
        with pdfplumber.open(io.BytesIO(content)) as document:
            candidates = [
                (i, p.extract_text() or "")
                for i, p in enumerate(document.pages)
                if any(
                    x in (p.extract_text() or "")
                    for x in (
                        "Ülke",
                        "Toplam Petrol İthalatı",
                        "Toplam Petrol İhracatı",
                    )
                )
            ]
    else:
        candidates = [
            (i, p.extract_text())
            for i, p in enumerate(reader.pages)
            if "Ülke" in p.extract_text()
        ]
    compact = lambda v: re.sub(r"\s+", "", (v or "").replace("-\n", "")).casefold()
    labels = {compact(c): c for c in PRODUCTS}
    labels.update(
        {
            compact(k): v
            for k, v in {
                "Benzin": "Benzin Türleri",
                "Motorin": "Motorin Türleri",
                "Fuel Oil": "Fuel Oil Türleri",
                "Havacılık": "Havacılık Yakıtları",
                "Denizcilik": "Denizcilik Yakıtları",
            }.items()
        }
    )
    if task["period"] < "2015-01":
        labels[compact("Motorin")] = "Motorin"
    labels.update(
        {
            compact("Rafineri Ara Ürünleri*"): "Rafineri Ara Ürünleri",
            compact("Diğerleri**"): "Diğerleri",
            compact("Diğerleri*"): "Diğerleri",
            compact(
                "Yüksek Kükürtlü Fuel Oil (Kükürt oranı %1i geçenler)"
            ): "Yüksek Kükürtlü Fuel Oil",
            compact(
                "Fuel Oil (Kükürt Oranı %0.1i geçen ancak %1i geçmeyenler)"
            ): "Fuel Oil Türleri",
        }
    )

    def numeric(v):
        if not v or not v.strip() or v.strip() == "-":
            return None
        return number(
            v.replace("\n", "").replace(" ", "").replace(".", "").replace(",", ".")
        )

    with pdfplumber.open(io.BytesIO(content)) as document:
        for i, text in candidates:
            # Only the combined country table is a national panel. Licence-holder
            # tables precede it in older reports and overlap its quantities.
            if task["period"] < "2015-01" and re.search(
                r"Tablo\s+\d+.{0,120}Lisans", text
            ):
                continue
            for geometry in document.pages[i].find_tables():
                table = geometry.extract()
                if (
                    table
                    and table[0]
                    and compact(table[0][-1]) in ("toplam", "geneltoplam")
                ):
                    column = geometry.rows[0].cells[-1]
                    if column:
                        words = None
                        for j, cells in enumerate(table[1:], 1):
                            if cells[-1] is None and geometry.rows[j].cells[0]:
                                words = words or document.pages[i].extract_words()
                                band = geometry.rows[j].cells[0]
                                found = [
                                    w["text"]
                                    for w in words
                                    if w["x0"] >= column[0] - 0.5
                                    and w["x1"] <= column[2] + 0.5
                                    and w["top"] >= band[1] - 0.5
                                    and w["bottom"] <= band[3] + 0.5
                                ]
                                if len(found) == 1:
                                    cells[-1] = found[0]
                if not table or not table[0]:
                    continue
                header_text = " ".join(c or "" for c in table[0])
                if re.search(
                    r"\d{2}\.\d{2}\.\d{2}\.\d{2}\.\d{4}|\d{4}\.\d{2}\.\d{2}\.\d{2}\.\d{2}",
                    header_text,
                ):
                    caption = re.search(r"Tablo\s+\d+[^\n]*", text)
                    if caption:
                        caption = caption[0]
                        if "Ocak" in caption and int(task["period"][5:]) != 1:
                            tariff_flow = None
                            continue
                        tariff_flow = (
                            "imports"
                            if "İthalat" in caption
                            else "exports"
                            if "İhracat" in caption
                            else None
                        )
                        if tariff_flow and not re.search(r"\(ton\)", caption, re.I):
                            raise ValueError("EPDK historical PDF unit unverified")
                    if not tariff_flow:
                        continue
                    headers = []
                    previous = ""
                    for cell in table[0]:
                        if cell is None:
                            headers.append(previous)
                            continue
                        cell = cell.replace("\n", " ")
                        # Vertical text is extracted backwards. The native GTIP
                        # digits provide a deterministic orientation check.
                        if re.search(
                            r"\d{2}\.\d{2}\.\d{2}\.\d{2}\.\d{4}", cell
                        ) and not re.search(r"\d{4}\.\d{2}", cell):
                            cell = cell[::-1]
                        if cell == "malpoT":
                            cell = "Toplam"
                        previous = cell
                        headers.append(cell)
                    native = tariff_pending.setdefault(tariff_flow, [headers, table[1]])
                    if native[0] != headers:
                        raise ValueError(
                            "EPDK historical PDF continuation header changed"
                        )
                    native.extend(table[2:])
                    if any(
                        " ".join((r[0] or "").split()).casefold()
                        in ("toplam", "genel toplam")
                        for r in table[2:]
                    ):
                        import xml.etree.ElementTree as ET

                        ns = {
                            "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                        }
                        q = lambda name: "{" + ns["w"] + "}" + name
                        node = ET.Element(q("tbl"))
                        for r in native:
                            tr = ET.SubElement(node, q("tr"))
                            for cell in r:
                                tc = ET.SubElement(tr, q("tc"))
                                t = ET.SubElement(tc, q("t"))
                                cell = " ".join((cell or "").split())
                                t.text = (
                                    "Genel Toplam"
                                    if cell.casefold() == "genel toplam"
                                    else "Toplam"
                                    if cell.casefold() == "toplam"
                                    else cell
                                )
                        rows.extend(word_tariff_table(node, task, tariff_flow, ns))
                        tariff_pending.pop(tariff_flow)
                    continue
                first = compact(table[0][0]).rstrip("*")
                if first in ("toplam", "geneltoplam"):
                    matches = [
                        k for k, v in pending.items() if len(v[2]) == len(table[0])
                    ]
                    if len(matches) != 1:
                        continue
                    key = matches[0]
                    native, observations, header, columns, total_col = pending.pop(key)
                    flow = key[0]
                    cells_to_read = table
                elif first in ("ülke", "ülkeler", ""):
                    header = [compact(c) for c in table[0]]
                    if not any(c in header for c in ("toplam", "geneltoplam")):
                        continue
                    # Comparison tables have two monthly quantity columns, not
                    # a country-by-product matrix.
                    if not any(c in labels for c in header):
                        continue
                    columns = [
                        (j, labels[c]) for j, c in enumerate(header) if c in labels
                    ]
                    if len(columns) < 3:
                        raise ValueError("EPDK ruled PDF product header changed")
                    if "Kümülatif" in text or re.search(
                        r"Ocak\s*[-–]\s*" + MONTHS[int(task["period"][5:]) - 1], text
                    ):
                        continue
                    flow = (
                        "imports"
                        if "İthalat" in text or "hampetrol" in header
                        else "exports"
                        if "İhracat" in text or any(k[0] == "exports" for k in pending)
                        else None
                    )
                    if not flow:
                        continue
                    key = (flow, tuple(label for _, label in columns))
                    total_col = (
                        header.index("geneltoplam")
                        if "geneltoplam" in header
                        else header.index("toplam")
                    )
                    previous = pending.pop(key, None)
                    native, observations = (
                        (previous[0], previous[1]) if previous else ([], [])
                    )
                    cells_to_read = table[1:]
                else:
                    continue
                for cells in cells_to_read:
                    if len(cells) != len(header):
                        raise ValueError("EPDK ruled PDF row changed")
                    name = " ".join((cells[0] or "").split())
                    if not name:
                        continue
                    values = [numeric(cells[j]) for j, _ in columns]
                    total = numeric(cells[total_col])
                    if total is None:
                        raise ValueError("EPDK ruled PDF row total missing")
                    difference = sum(v or 0 for v in values) - total
                    native.append((name, values))
                    for (_, label), v in zip(columns, values):
                        row = observation(task, name, label, v, flow)
                        if task["period"] < "2015-01" and label == "Ham Petrol":
                            row["native_product_definitions"] = [
                                "Ham petrol: includes condensate; no separate condensate quantity reported"
                            ]
                        if abs(difference) > 0.15:
                            row["validation_flags"] = {
                                "native_row_total_difference": difference
                            }
                        observations.append(row)
                    if name in ("Toplam", "Genel Toplam"):
                        break
                if not native or native[-1][0] not in ("Toplam", "Genel Toplam"):
                    pending[key] = (native, observations, header, columns, total_col)
                    continue
                for j in range(len(columns)):
                    difference = sum(v[j] or 0 for _, v in native[:-1]) - (
                        native[-1][1][j] or 0
                    )
                    if abs(difference) > max(0.2, len(native) * 0.01):
                        for row in observations:
                            if row["code_label"] == columns[j][1]:
                                row["source_total_inconsistent"] = True
                                row.setdefault("validation_flags", {})[
                                    "native_column_total_difference"
                                ] = difference
                rows.extend(observations)
    if pending or tariff_pending:
        raise ValueError("EPDK country table continuation or published total missing")
    if not rows:
        raise ValueError("EPDK monthly ruled country PDF tables unsupported or absent")
    return rows


def word_tariff_table(node, task, flow, ns):
    """Expand OOXML column spans; sum licence-holder columns only within a GTIP."""
    tariff = {
        "271012110000": ("special_processing_products", "Special processing products"),
        "271012490011": ("gasoline", "Kurşunsuz Benzin 98 Oktan"),
        "271019480018": ("other_regulatory_products", "Other regulatory products"),
        "271019680021": ("marine_fuels", "Denizcilik Yakıtı"),
        "271019310000": ("special_processing_products", "Special processing products"),
        "271019480019": ("other_regulatory_products", "Other regulatory products"),
        "271019510000": ("special_processing_products", "Special processing products"),
        "290919900013": ("oxygenates", "MTBE"),
        "271012310000": ("aviation_gasoline", "Uçak Benzini"),
        "271019210000": ("jet", "Jet Yakıtı"),
        "271019430011": ("diesel", "Motorin"),
        "271020110011": ("diesel_regulatory_blends", "Motorin (Biodizel İhtiva Eden)"),
        "271019640029": ("other_regulatory_products", "Other regulatory products"),
        "271019640011": ("fuel_oil", "Fuel Oil Türleri"),
        "271019620011": ("fuel_oil", "Fuel Oil Türleri"),
        "271012450011": ("gasoline", "Kurşunsuz Benzin 95 Oktan"),
        "271019680011": ("fuel_oil", "Yüksek Kükürtlü Fuel Oil"),
        "271019470014": ("marine_diesel", "Deniz Motorini"),
        "271019470018": ("other_regulatory_products", "Other regulatory products"),
        "271019680015": ("marine_fuels", "Denizcilik Yakıtı"),
        "271019680017": ("marine_fuels", "Denizcilik Yakıtı"),
        "271019680022": ("marine_fuels", "Denizcilik Yakıtı"),
        "271012250000": ("other_regulatory_products", "Other regulatory products"),
    }
    native = []
    for tr in node.findall("w:tr", ns):
        expanded = []
        for cell in tr.findall("w:tc", ns):
            text = "".join(t.text or "" for t in cell.findall(".//w:t", ns)).strip()
            span = cell.find("w:tcPr/w:gridSpan", ns)
            expanded.extend(
                [text]
                * int(span.get("{" + ns["w"] + "}val") if span is not None else 1)
            )
        native.append(expanded)
    header = native[0]
    groups = defaultdict(list)
    refs = {}
    for i, label in enumerate(header):
        compact = re.sub(r"\s+", "", label)
        code = re.search(r"(\d{4}\.\d{2}\.\d{2}\.\d{2}\.\d{2})", compact)
        if code:
            key = code[1].replace(".", "")
            if key not in tariff:
                raise ValueError("EPDK historical GTIP mapping unverified: " + key)
            refs[key] = (tariff[key], label)
            groups[key].append(i)
        elif label == "Ham Petrol":
            refs["crude"] = (("crude", "Ham Petrol"), label)
            groups["crude"].append(i)
        else:
            clean = " ".join(label.split())
            aliases = {
                "Ara Ürünler": "Rafineri Ara Ürünleri",
                "Deniz Motorini (DMA)": "Deniz Motorini",
            }
            clean = aliases.get(clean, clean)
            if clean.startswith("Denizcilik Yakıtı ("):
                clean = "Denizcilik Yakıtı"
            if clean in PRODUCTS:
                key = "group:" + clean
                refs[key] = ((PRODUCTS[clean], clean), label)
                groups[key].append(i)
    totals = [
        i
        for i, h in enumerate(header)
        if re.sub(r"\s+", "", h).casefold() == "geneltoplam"
    ]
    if not totals:
        totals = [i for i, h in enumerate(header) if h == "Toplam"]
    if len(totals) != 1:
        raise ValueError("EPDK historical national table total absent")
    total_column = totals[0]
    result = []
    parsed = []
    numeric = lambda v: (
        None
        if not v.strip() or v.strip() == "-"
        else number(v.replace(".", "").replace(",", "."))
    )
    for cells in native[2:]:
        if not cells[0].strip():
            continue
        if cells[0] == "Ülke":
            if cells != header:
                raise ValueError("EPDK historical Word continuation header changed")
            continue
        if len(cells) != len(header):
            raise ValueError("EPDK historical grid changed")
        vals = {
            key: [numeric(cells[i]) for i in indices] for key, indices in groups.items()
        }
        quantities = {
            key: sum(v for v in values if v is not None)
            if any(v is not None for v in values)
            else None
            for key, values in vals.items()
        }
        total = numeric(cells[total_column])
        if total is None:
            raise ValueError("EPDK historical row total absent")
        difference = sum(v or 0 for v in quantities.values()) - total
        parsed.append((cells[0], quantities))
        for key, value in quantities.items():
            (product, label), definition = refs[key]
            # observation() validates the native country and reporting metadata.
            row = observation(task, cells[0], "Ham Petrol", value, flow, [definition])
            row.update(
                product=product,
                code="EPDK:GTIP:" + key,
                code_label=label,
                classification="EPDK historical GTIP and licence-holder groups",
            )
            if abs(difference) > max(0.2, len(groups) * 0.6):
                row["validation_flags"] = {"native_row_total_difference": difference}
            result.append(row)
        if cells[0] in ("Toplam", "Genel Toplam"):
            break
    if not parsed or parsed[-1][0] not in ("Toplam", "Genel Toplam"):
        raise ValueError("EPDK historical country total absent")
    for key in groups:
        difference = sum(values[key] or 0 for _, values in parsed[:-1]) - (
            parsed[-1][1][key] or 0
        )
        if abs(difference) > max(0.2, len(parsed) * 0.6):
            for row in result:
                if row["code"] == "EPDK:GTIP:" + key:
                    row["source_total_inconsistent"] = True
                    row.setdefault("validation_flags", {})[
                        "native_column_total_difference"
                    ] = difference
    return result


def binary_word(content):
    """Read binary DOC via a bounded, isolated LibreOffice conversion."""
    import os, shutil, subprocess, tempfile, hashlib
    from backend.common.common import ROOT

    directory_cache = ROOT / "data/raw/petroleum_trade/word_conversions"
    original_sha = hashlib.sha256(content).hexdigest()
    metadata = directory_cache / (original_sha + ".json")
    if metadata.exists():
        ref = json.loads(metadata.read_text())
        converted = (directory_cache / (ref["sha256"] + ".docx")).read_bytes()
        if hashlib.sha256(converted).hexdigest() != ref["sha256"]:
            raise ValueError("EPDK converted Word checksum mismatch")
        return converted
    executable = (
        os.getenv("EPDK_SOFFICE")
        or shutil.which("soffice")
        or shutil.which("libreoffice")
    )
    mac = "/Applications/LibreOffice.app/Contents/MacOS/soffice"
    if not executable and Path(mac).exists():
        executable = mac
    if not executable:
        raise ValueError(
            "EPDK binary Word requires LibreOffice (soffice or EPDK_SOFFICE); original report retained"
        )
    with tempfile.TemporaryDirectory(prefix="epdk-doc-") as directory:
        directory = Path(directory)
        source = directory / "report.doc"
        source.write_bytes(content)
        try:
            subprocess.run(
                [
                    executable,
                    "-env:UserInstallation=" + (directory / "profile").as_uri(),
                    "--headless",
                    "--convert-to",
                    "docx",
                    "--outdir",
                    str(directory),
                    str(source),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=600,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError(
                "EPDK binary Word conversion failed ("
                + type(exc).__name__
                + "); original report retained"
            ) from exc
        output = directory / "report.docx"
        if not output.exists():
            raise ValueError("EPDK binary Word converter produced no document")
        converted = output.read_bytes()
        digest = hashlib.sha256(converted).hexdigest()
        from backend.storage.path_io import atomic_write_bytes

        atomic_write_bytes(directory_cache / (digest + ".docx"), converted)
        atomic_write_json(
            dict(
                original_sha256=original_sha,
                sha256=digest,
                converter="LibreOffice isolated headless DOC to DOCX",
            ),
            metadata,
        )
        return converted


def aligned_modern_pdf(content, task):
    """Use right-aligned native cells, retaining blanks in shaded 2026 matrices."""
    import pdfplumber

    labels = [
        "Ham Petrol",
        "Benzin Türleri",
        "Motorin Türleri",
        "Fuel Oil Türleri",
        "Havacılık Yakıtları",
        "Denizcilik Yakıtları",
        "Gazyağı",
        "Diğer Ürünler",
    ]
    numeric = re.compile(r"\d[\d.]*(?:,\d{2})?")
    with pdfplumber.open(io.BytesIO(content)) as document:
        for page in document.pages:
            text = page.extract_text() or ""
            caption = re.search(r"Tablo\s+2\.1\.1[^\n]*Ülkelere Göre İthalat", text)
            if not caption:
                continue
            if period(caption[0]) != task["period"]:
                raise ValueError("EPDK aligned PDF month mismatch")
            # Headers can wrap vertically. Verify the same published sequence
            # using the independent PDF text extractor.
            native = (
                PdfReader(io.BytesIO(content))
                .pages[page.page_number - 1]
                .extract_text()
            )
            header = next(
                (
                    line
                    for line in native.splitlines()
                    if "Ham Petrol" in line and "Pay (%)" in line
                ),
                None,
            )
            if not header:
                continue
            columns = sorted(
                (label for label in labels if label in header), key=header.index
            )
            rest = header
            for label in columns:
                rest = rest.replace(label, "")
            if re.sub(r"\s+", "", rest) != "ÜlkeToplamPay(%)":
                raise ValueError("EPDK aligned PDF header changed")
            groups = []
            for word in sorted(page.extract_words(), key=lambda w: (w["top"], w["x0"])):
                group = next((g for g in groups if abs(g[0] - word["top"]) < 2), None)
                if group is None:
                    group = [word["top"], []]
                    groups.append(group)
                group[1].append(word)
            count = len(columns) + 2
            baseline = next(
                (
                    g
                    for g in groups
                    if sum(bool(numeric.fullmatch(w["text"])) for w in g[1]) == count
                ),
                None,
            )
            if baseline is None:
                raise ValueError("EPDK aligned PDF complete reference row absent")
            rights = sorted(
                w["x1"] for w in baseline[1] if numeric.fullmatch(w["text"])
            )
            rows = []
            parsed = []
            for top, words in sorted(groups):
                if top < baseline[0] - 2:
                    continue
                words = sorted(words, key=lambda w: w["x0"])
                name = " ".join(
                    w["text"]
                    for w in words
                    if w["x1"] < rights[0] - 45 and not numeric.fullmatch(w["text"])
                )
                if not name:
                    continue
                values = [None] * count
                for word in words:
                    if not numeric.fullmatch(word["text"]):
                        continue
                    column = min(
                        range(count), key=lambda j: abs(rights[j] - word["x1"])
                    )
                    if (
                        abs(rights[column] - word["x1"]) > 5
                        or values[column] is not None
                    ):
                        raise ValueError("EPDK aligned PDF cell position changed")
                    values[column] = float(
                        word["text"].replace(".", "").replace(",", ".")
                    )
                if values[-2] is None:
                    raise ValueError("EPDK aligned PDF row total absent")
                difference = sum(v or 0 for v in values[:-2]) - values[-2]
                parsed.append((name, values[:-2]))
                for label, value in zip(columns, values):
                    row = observation(task, name, label, value, "imports")
                    if abs(difference) > 0.1:
                        row["validation_flags"] = {
                            "native_row_total_difference": difference
                        }
                    rows.append(row)
                if name == "Toplam":
                    break
            if not parsed or parsed[-1][0] != "Toplam":
                raise ValueError("EPDK aligned PDF published total absent")
            for j, label in enumerate(columns):
                difference = sum(v[j] or 0 for _, v in parsed[:-1]) - (
                    parsed[-1][1][j] or 0
                )
                if abs(difference) > 0.2:
                    for row in rows:
                        if row["code_label"] == label:
                            row["source_total_inconsistent"] = True
                            row.setdefault("validation_flags", {})[
                                "native_column_total_difference"
                            ] = difference
            return rows
    raise ValueError("EPDK aligned monthly PDF matrix absent")


def modern_text_pdf(content, task):
    """Read the verified 2026 country matrix when shaded cells lack ruling lines."""
    reader = PdfReader(io.BytesIO(content))
    labels = [
        "Ham Petrol",
        "Benzin Türleri",
        "Motorin Türleri",
        "Fuel Oil Türleri",
        "Havacılık Yakıtları",
        "Denizcilik Yakıtları",
        "Gazyağı",
        "Diğer Ürünler",
    ]
    for page in reader.pages:
        text = page.extract_text()
        caption = re.search(r"Tablo\s+2\.1\.1[^\n]*Ülkelere Göre İthalat", text)
        if not caption:
            continue
        if period(caption[0]) != task["period"]:
            raise ValueError("EPDK monthly text PDF month mismatch")
        lines = text.splitlines()
        index = next(
            (
                i
                for i, line in enumerate(lines)
                if "Ham Petrol" in line and "Pay (%)" in line
            ),
            None,
        )
        if index is None:
            continue
        header = lines[index]
        columns = sorted(
            (label for label in labels if label in header), key=header.index
        )
        rest = header
        for label in columns:
            rest = rest.replace(label, "")
        if re.sub(r"\s+", "", rest) != "ÜlkeToplamPay(%)" or len(columns) < 4:
            raise ValueError("EPDK monthly text PDF header changed")
        rows = []
        native = []
        pending = ""
        for line in lines[index + 1 :]:
            line = (pending + " " + line).strip()
            amounts = list(re.finditer(r"(?<!\S)\d[\d.]*(?:,\d{2})?(?!\S)", line))
            if not amounts:
                pending = line
                continue
            if len(amounts) != len(columns) + 2:
                raise ValueError("EPDK monthly text PDF quantity count changed")
            name = line[: amounts[0].start()].strip()
            if not name or re.sub(r"\s+", "", line[amounts[0].start() :]) != "".join(
                m[0] for m in amounts
            ):
                raise ValueError("EPDK monthly text PDF row changed")
            values = [float(m[0].replace(".", "").replace(",", ".")) for m in amounts]
            pending = ""
            difference = sum(values[:-2]) - values[-2]
            native.append((name, values[:-2]))
            for label, value in zip(columns, values):
                row = observation(task, name, label, value, "imports")
                if abs(difference) > 0.1:
                    row["validation_flags"] = {
                        "native_row_total_difference": difference
                    }
                rows.append(row)
            if name == "Toplam":
                break
        if not native or native[-1][0] != "Toplam":
            raise ValueError("EPDK monthly text PDF published total absent")
        for j, label in enumerate(columns):
            difference = sum(values[j] for _, values in native[:-1]) - native[-1][1][j]
            if abs(difference) > 0.2:
                for row in rows:
                    if row["code_label"] == label:
                        row["source_total_inconsistent"] = True
                        row.setdefault("validation_flags", {})[
                            "native_column_total_difference"
                        ] = difference
        return rows
    raise ValueError("EPDK monthly text PDF matrix absent")


def report(content, task, config=None):
    if content.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        import hashlib

        converted = binary_word(content)
        rows = report(converted, task, config)
        for row in rows:
            row.update(
                parser="LibreOffice binary DOC conversion; native monthly country tables",
                derived_document_sha256=hashlib.sha256(converted).hexdigest(),
            )
        return rows
    if content.startswith(b"%PDF"):
        try:
            return table_pdf(content, task, config)
        except ValueError:
            if task["period"] < "2026-01":
                raise
            # Modern reports use detached shaded totals. The independently
            # validated positioned-cell parser reconciles their import table.
            try:
                rows = modern_text_pdf(content, task)
            except ValueError:
                try:
                    rows = aligned_modern_pdf(content, task)
                except ValueError:
                    rows = pdf(content, task, config)
            for row in rows:
                row["parser"] = (
                    "positioned monthly imports; exports supplied by separate annex"
                )
            return rows
    import zipfile
    import xml.etree.ElementTree as ET

    if not content.startswith(b"PK"):
        raise ValueError("EPDK legacy report format unsupported")
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    document = ET.fromstring(
        zipfile.ZipFile(io.BytesIO(content)).read("word/document.xml")
    )
    body = document.find("w:body", ns)
    context = []
    rows = []
    full_text = " ".join(t.text or "" for t in document.findall(".//w:t", ns))
    cover_period = report_period(full_text)
    if cover_period != task["period"]:
        raise ValueError("EPDK Word reporting month mismatch")
    definitions = re.findall(
        r"\b\d{4}\.\d{2}\.\d{2}\.\d{2}\.\d{2}[^;]{0,180}", full_text[:12000]
    )

    def cell_text(node):
        return "".join(t.text or "" for t in node.findall(".//w:t", ns)).strip()

    for node in body:
        if node.tag.endswith("}p"):
            text = cell_text(node)
            if text:
                context.append(text)
            continue
        if not node.tag.endswith("}tbl"):
            continue
        caption = next(
            (t for t in reversed(context) if t.startswith("Tablo ")),
            context[-1] if context else "",
        )
        native = [
            [cell_text(c) for c in tr.findall("w:tc", ns)]
            for tr in node.findall("w:tr", ns)
        ]
        if not native or native[0][0] != "Ülke":
            continue
        # Monthly country tables only: cumulative and companies are excluded.
        if "Kümülatif" in caption or "Ocak-" in caption or "Ocak -" in caption:
            continue
        if (period(caption) or cover_period) != task["period"]:
            continue
        if not re.search(r"\(\s*ton\s*\)", caption, re.I) and not re.search(
            r"tüm veriler.{0,100}ton.{0,25}cins", full_text, re.I
        ):
            raise ValueError(
                "EPDK Word quantity unit unverified: " + task["period"] + " " + caption
            )
        flow = (
            "imports"
            if "İthalat" in caption
            else "exports"
            if "İhracat" in caption
            else None
        )
        if not flow:
            continue
        if any(re.match(r"\d{4}\.", c.strip()) for c in native[0]) or (
            len(native) > 1 and not native[1][0].strip()
        ):
            rows.extend(word_tariff_table(node, task, flow, ns))
            continue
        normalized = [re.sub(r"\s+", "", c).casefold() for c in native[0]]
        labels = {re.sub(r"\s+", "", c).casefold(): c for c in PRODUCTS}
        columns = [(i, labels[c]) for i, c in enumerate(normalized) if c in labels]
        total_col = next((i for i, c in enumerate(native[0]) if c == "Toplam"), None)
        if not columns or total_col is None:
            raise ValueError("EPDK Word country header changed")

        def numeric(value):
            return (
                None
                if not value.strip() or value.strip() == "-"
                else number(value.replace(".", "").replace(",", "."))
            )

        table_rows = []
        for r in native[1:]:
            if len(r) != len(native[0]):
                raise ValueError("EPDK Word country row changed")
            values = [numeric(r[i]) for i, _ in columns]
            total = numeric(r[total_col])
            if total is None:
                raise ValueError("EPDK Word row total absent")
            difference = sum(v or 0 for v in values) - total
            table_rows.append((r[0], values))
            for (_, label), v in zip(columns, values):
                row = observation(task, r[0], label, v, flow, definitions)
                if abs(difference) > 0.15:
                    row["validation_flags"] = {
                        "native_row_total_difference": difference
                    }
                rows.append(row)
            if r[0] in ("Toplam", "Genel Toplam"):
                break
        if not table_rows or table_rows[-1][0] not in ("Toplam", "Genel Toplam"):
            raise ValueError("EPDK Word published total absent")
        tolerance = max(0.2, len(table_rows) * 0.01)
        for i in range(len(columns)):
            difference = sum(r[i] or 0 for _, r in table_rows[:-1]) - (
                table_rows[-1][1][i] or 0
            )
            if abs(difference) > tolerance:
                label = columns[i][1]
                for row in rows:
                    if row["flow"] == flow and row["code_label"] == label:
                        row["source_total_inconsistent"] = True
                        row.setdefault("validation_flags", {})[
                            "native_column_total_difference"
                        ] = difference
    if not rows:
        raise ValueError("EPDK monthly country Word tables unsupported or absent")
    return rows


def sync(root, *, budget=4, transport, now=None):
    from backend.collectors.petroleum_trade.partitions import read, commit

    now = now or datetime.now(timezone.utc)
    reports = transport(collection_url(INDEX), timeout=(15, 60))
    reports.raise_for_status()
    stats = transport(collection_url(STATS), timeout=(15, 60))
    stats.raise_for_status()
    tasks = discover(reports.content, stats.content)
    tasks = [t for t in tasks if t["period"] >= "2012-01"]
    manifest = read(
        root / "data/clean/petroleum_trade/manifest.json", {"partitions": {}}
    )
    deferred_path = root / "state/epdk_deferred.json"
    deferred = read(deferred_path, {})
    task_ids = {t["id"] for t in tasks}
    deferred = {
        k: v
        for k, v in deferred.items()
        if k in task_ids and k not in manifest["partitions"]
    }
    candidates = []
    for t in tasks:
        if deferred.get(t["id"], {}).get("retry_after", "") > now.isoformat():
            continue
        old = manifest["partitions"].get(t["id"])
        if old:
            saved = read(root / old["file"], {})["task"]
            if (
                all(
                    saved.get(k) == t.get(k)
                    for k in ("url", "published_at", "revised_at")
                )
                and old["checked_at"][:10]
                > (now - timedelta(days=30)).date().isoformat()
            ):
                continue
        candidates.append(t)
    errors = []
    for t in candidates[:budget]:
        digest = None
        try:
            response = transport(collection_url(t["url"]), timeout=(10, 40))
            response.raise_for_status()
            import hashlib
            from backend.storage.path_io import atomic_write_bytes

            digest = hashlib.sha256(response.content).hexdigest()
            atomic_write_bytes(
                root / f"data/raw/petroleum_trade/{digest}.bin", response.content
            )
            rows = (report if t["kind"] in ("pdf", "report") else annex)(
                response.content, t
            )
            commit(root, manifest, t, response.content, rows)
            deferred.pop(t["id"], None)
            print(f"EPDK {t['id']}: {len(rows)} verified observations", flush=True)
        except Exception as exc:
            error = dict(
                partition=t["id"],
                detail=str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
            )
            errors.append(error)
            if digest:
                error["raw_sha256"] = digest
            deferred[t["id"]] = dict(
                **error,
                checked_at=utc_now(),
                retry_after=(now + timedelta(days=7)).isoformat(),
            )
            print(f"EPDK {t['id']}: {error['detail']}", flush=True)
        atomic_write_json(deferred, deferred_path)
    return dict(
        status="error"
        if errors
        else "partial"
        if len(candidates) > budget or deferred
        else "ok",
        partitions=sum(
            e["source"] == "EPDK regulatory" for e in manifest["partitions"].values()
        ),
        planned_partitions=len(tasks),
        awaiting_data_partitions=len(deferred),
        errors=errors,
        detail=(
            "License-holder regulatory reports in tonnes, separate from customs. Aviation includes "
            "aviation gasoline/jet/SAF; diesel includes biodiesel/GTL/HVO. Export totals include bunker "
            "deliveries. Import origin basis unverified; missing PDF cells remain null."
        ),
    )
