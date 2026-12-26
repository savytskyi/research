"""Generate small documents from invented values and parser-facing labels."""

import calendar
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import Workbook
from openpyxl.styles import PatternFill
from openpyxl.utils.datetime import to_excel
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.collectors.official_inventories.parsers import UK_COLUMNS


def workbook_bytes(book):
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def uk_monthly_stocks():
    book = Workbook()
    sheet = book.active
    sheet.title = "Month"
    sheet.append(["Petroleum stocks (thousand tonnes)"])
    sheet.cell(7, 1, "Period")
    for col, (name, _, _) in enumerate(UK_COLUMNS, start=2):
        sheet.cell(7, col, f"{name} [note 1]" if col == 2 else name)
    for month in range(1, 13):
        values = [
            -month if scope == "net_bilateral" else month * 100 + i
            for i, (_, _, scope) in enumerate(UK_COLUMNS)
        ]
        sheet.append([f"{calendar.month_name[month]} 2024", *values])
    book.create_sheet("Notes").append(["Synthetic stocks"])
    return workbook_bytes(book)


def steo_publication(day):
    from backend.collectors.steo.publication import date_cutoff

    instant = date_cutoff(date.fromisoformat(day) + timedelta(days=1))
    return dict(
        published_date=day, available_at=instant.astimezone(timezone.utc).isoformat()
    )


def steo_release(*, brent_revision=0, edition="September 2026"):
    book = Workbook()
    prices = book.active
    prices.title = "2tab"
    supply = book.create_sheet("3atab")
    inventories = book.create_sheet("3btab")
    production = book.create_sheet("3ctab")

    def header(sheet, units):
        sheet.append([edition])
        sheet.append([None, f"Table 1 ({units})"])
        sheet.append([None, None, 2026])
        sheet.append([None, None, *calendar.month_abbr[1:]])

    for sheet, units in [
        (prices, "dollars per barrel"),
        (supply, "million barrels per day"),
        (inventories, "million barrels"),
        (production, "million barrels per day"),
    ]:
        header(sheet, units)

    def series(sheet, code, name, values, shade=True):
        sheet.append([code, name, *values])
        if shade:
            for cell in sheet[sheet.max_row][10:]:
                cell.fill = PatternFill("solid", fgColor="FFD9D9D9")

    series(
        prices, "brepuus", "Brent", [54 + month + brent_revision for month in range(12)]
    )
    series(prices, "wtipuus", "WTI", [51 + month for month in range(12)])
    series(
        supply, "papr_world", "World supply", [102 + month / 10 for month in range(12)]
    )
    series(
        supply, "patc_world", "World demand", [100 + month / 10 for month in range(12)]
    )
    series(supply, "papr_sa", "Saudi Arabia", [3] * 8 + ["--", None, "(s)", None])
    series(inventories, "pasc_oecd_t3", "OECD stocks", [250] * 12)
    series(production, "cops_opec", "OPEC crude", [20] * 12)
    series(
        production,
        "papr_world",
        "Duplicate world supply",
        [102 + month / 10 for month in range(12)],
    )
    return workbook_bytes(book)


def steo_market(kind):
    book = Workbook()
    sheet = book.active
    if kind == "wti_probabilities":
        sheet.title = "Data"
        sheet.append(
            [
                "Short-Term Energy Outlook, September 2025",
                "Window ending September 4, 2025",
            ]
        )
        sheet.append(["Month", "Futures", "Volatility", "Price < $60", "Price > $80"])
        sheet.append([to_excel(datetime(2025, 9, 1)), 68, 0.21, 0.18, "(a)"])
    else:
        sheet.title = "1"
        sheet.append(
            [
                "Short-Term Energy Outlook, October 2026",
                "Window ending September 29, 2026",
            ]
        )
        sheet.append([None, None, None, "WTIPUUS", "Settle"])
        sheet.append([None, to_excel(datetime(2026, 9, 1)), None, 59, 57])
        sheet.append([None, to_excel(datetime(2026, 10, 1)), None, 63, 61])
        sheet.append([None, to_excel(datetime(2026, 11, 1)), None, None, 62])
    return workbook_bytes(book)


def text_pdf(lines, *, following_pages=()):
    """Emit positioned PDF text without font files or captured graphics."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for page_lines in (lines, *following_pages):
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            }
        )
        commands = []
        for y, line in enumerate(page_lines, start=1):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"BT /F1 10 Tf 36 {792 - y * 18} Td ({escaped}) Tj ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = stream
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def epdk_word():
    """A minimal DOCX parser input with a blank quantity and a separate cumulative table."""

    def element(parent, name):
        return ET.SubElement(parent, f"{{{WORD_NS}}}{name}")

    def paragraph(parent, text):
        element(element(element(parent, "p"), "r"), "t").text = text

    document = ET.Element(f"{{{WORD_NS}}}document")
    body = element(document, "body")
    paragraph(body, "Petrol Piyasası Sektör Raporu / Temmuz 2024")
    tables = [
        ("Tablo 1 Temmuz 2024 İthalat (ton)", ("Norveç", "", "7,5", "7,5")),
        (
            "Tablo 2 Ocak-Temmuz 2024 Kümülatif İthalat (ton)",
            ("Norveç", "80", "90", "170"),
        ),
    ]
    for caption, values in tables:
        paragraph(body, caption)
        table = element(body, "tbl")
        for cells in [
            ("Ülke", "Ham Petrol", "Motorin Türleri", "Toplam"),
            values,
            ("Toplam", *values[1:]),
        ]:
            row = element(table, "tr")
            for value in cells:
                paragraph(element(row, "tc"), value)

    out = BytesIO()
    with ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", ET.tostring(document, encoding="utf-8"))
    return out.getvalue()


def japan_trade_csv(*, total=False):
    """Include blank and zero cells, a future month, and the annual totals columns."""
    import csv
    from io import StringIO

    columns = ["Exp or Imp", "Year", "HS", "Unit1", "Unit2"]
    if not total:
        columns.append("Country")
    columns.extend(
        f"{field}-{month}"
        for month in (*calendar.month_abbr[1:], "Year")
        for field in ("Quantity1", "Quantity2", "Value")
    )
    row = {
        "Exp or Imp": "2",
        "Year": "2024",
        "HS": " '270900900'",
        "Country": "901",
        "Unit1": "KL",
        "Quantity1-Jan": 0,
        "Value-Jan": 2,
        "Value-Feb": 7,
        "Value-Mar": 71,
        "Value-Year": 777,
    }
    out = StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerow(row)
    writer.writerow({**row, "HS": "27XXXXXXA"})  # Disclosure suppression bucket.
    return out.getvalue().encode()


def india_trade_html(unit="KGS"):
    headers = (
        "No.",
        "Country",
        "Jan-2023",
        "Jan-2024 revisable",
        "Change",
        "Previous FY",
        "FY to date",
        "Share",
    )
    rows = (
        ("1", "Norway", "6", "1,200", "0", "999", "888", "0"),
        ("", "Total", "10", "1,500", "0", "999", "888", "0"),
    )
    head = "".join(f"<th>{label}</th>" for label in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in rows
    )
    return (
        f"<h1>Import :: Commodity wise all Countries</h1><p>Values in Quantity</p>"
        f"<p>Commodity: 27090000 Crude oil Unit: {unit} Report Dated: 2 April 2024</p>"
        f"<table id='example1'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    ).encode()


def epdk_export_annex():
    book = Workbook()
    monthly = book.active
    monthly.append(["Temmuz 2024 Dönemi Ülkelere Göre Petrol İhracatı"])
    monthly.append(["Ülke", "Motorin Türleri", "Benzin Türleri"])
    monthly.append(["Norveç", 7, None])
    monthly.append(["Toplam", 7, None])
    monthly.append(["Şirket A", 90, 90])
    book.create_sheet("Companies").append(["Sample rows for a different scope"])
    return workbook_bytes(book)
