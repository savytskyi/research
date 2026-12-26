"""Verified PAJ personal-use weekly tables and separately licensed KNOC annual CSV."""

import calendar
import csv
from datetime import date, timedelta
import io
import re
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from backend.collectors.asian_oil.evidence import record


def discover_paj(content, base):
    result = []
    for a in BeautifulSoup(content, "html.parser").find_all("a", href=True):
        url = urljoin(base, a["href"])
        if urlparse(url).hostname == "stats.paj.gr.jp" and re.search(
            r"/(?:current|\d{8})_en_n2\.html$", url
        ):
            result.append(
                dict(
                    url=url,
                    kind="paj",
                    title="PAJ All Japan weekly " + url.rsplit("/", 1)[-1],
                )
            )
    if not result:
        raise ValueError(
            "PAJ free table links missing; terms/login response is not data"
        )
    return result


def discover_knoc(content, base):
    soup = BeautifulSoup(content, "html.parser")
    text = soup.get_text(" ", strip=True)
    if "이용허락범위 제한 없음" not in text:
        raise ValueError("KNOC open-data licence marker changed")
    for script in soup.find_all("script", type="application/ld+json"):
        import json

        data = json.loads(script.string or script.get_text())
        if not isinstance(data, dict):
            continue
        distributions = data.get("distribution", [])
        if isinstance(distributions, dict):
            distributions = [distributions]
        for item in distributions:
            url = item.get("contentUrl", "")
            if (
                urlparse(url).hostname == "www.data.go.kr"
                and "/cmm/cmm/fileDownload.do?" in url
            ):
                return [
                    dict(
                        url=url,
                        kind="knoc",
                        title="KNOC domestic product consumption annual CSV",
                    )
                ]
    raise ValueError("KNOC public original file URL missing")


def paj(content):
    soup = BeautifulSoup(content, "html.parser")
    text = soup.get_text(" ", strip=True)
    if "- ALL Japan -" not in text:
        raise ValueError("PAJ national scope missing")
    match = re.search(
        r"Current Week\s+(\d{2})/([A-Za-z]{3})/(20\d{2})\s*[-〜～]\s*(\d{2})/([A-Za-z]{3})",
        text,
    )
    if not match:
        raise ValueError("PAJ reporting week missing")
    months = {m: i for i, m in enumerate(calendar.month_abbr) if m}
    start = date(int(match[3]), months[match[2]], int(match[1]))
    year = start.year + (months[match[5]] < start.month)
    end = date(year, months[match[5]], int(match[4]))
    if (end - start).days != 6 or end.weekday() != 5:
        raise ValueError("PAJ week interval changed")
    tables = [t for t in soup.find_all("table") if not t.find("table")]
    rows = []
    found = set()
    selections = {
        "Crude Input(KL)": (
            "crude",
            "throughput",
            "paj:all_japan_atmospheric_input",
            "kl",
            "PAJ atmospheric-distillation input: crude/raw oil/fuel oil, excluding slop; not identical to METI crude processing.",
        ),
        "Util. Rate against BPSD": (
            "crude",
            "utilization",
            "paj:operable_bpsd",
            "%",
            "PAJ reported utilization against weekly operable capacity (BPSD); suspended capacity deducted.",
        ),
        "Util. Rate against BPCD": (
            "crude",
            "utilization",
            "paj:designed_bpcd",
            "%",
            "PAJ reported utilization against designed calendar-day capacity (BPCD); distinct from operable capacity.",
        ),
        "Crude Oil": (
            "crude",
            "stocks",
            "paj:crude_stocks",
            "kl",
            "PAJ surveyed crude stocks; territorial-ocean stocks excluded.",
        ),
        "Gasoline": (
            "gasoline",
            "stocks",
            "paj:finished_products",
            "kl",
            "PAJ finished gasoline stocks; current publication suspended, n.a. is missing.",
        ),
        "Jet": (
            "jet_kerosene",
            "stocks",
            "paj:finished_products",
            "kl",
            "PAJ finished jet stocks; current publication suspended, n.a. is missing.",
        ),
        "Kerosene": (
            "other_kerosene",
            "stocks",
            "paj:finished_products",
            "kl",
            "PAJ finished kerosene stocks; current publication suspended, n.a. is missing.",
        ),
        "Gas Oil(Diesel)": (
            "diesel_gasoil",
            "stocks",
            "paj:finished_products",
            "kl",
            "PAJ finished diesel stocks; current publication suspended, n.a. is missing.",
        ),
        "Unfinished Gasoline": (
            "unfinished_gasoline",
            "stocks",
            "paj:unfinished",
            "kl",
            "PAJ unfinished gasoline stocks, not finished product inventory.",
        ),
        "Unfinished Kerosene": (
            "unfinished_kerosene",
            "stocks",
            "paj:unfinished",
            "kl",
            "PAJ unfinished kerosene stocks, not finished product inventory.",
        ),
        "Unfinished Gas Oil": (
            "unfinished_diesel",
            "stocks",
            "paj:unfinished",
            "kl",
            "PAJ unfinished gas oil stocks, not finished product inventory.",
        ),
        "Unfinished AFO": (
            "unfinished_afo",
            "stocks",
            "paj:unfinished",
            "kl",
            "PAJ unfinished A fuel oil stocks, not finished product inventory.",
        ),
        "Feed Stocks": (
            "refinery_feedstocks",
            "stocks",
            "paj:unfinished",
            "kl",
            "PAJ feed stocks, separate from crude and finished products.",
        ),
    }
    for table in tables:
        for tr in table.find_all("tr"):
            cells = [
                c.get_text(" ", strip=True)
                for c in tr.find_all(["td", "th"], recursive=False)
            ]
            if not cells or cells[0] not in selections:
                continue
            label = cells[0]
            if label in found:
                raise ValueError("Duplicate PAJ measurement")
            found.add(label)
            product, metric, scope, unit, definition = selections[label]
            values = cells[-3:-1]
            if len(values) != 2:
                raise ValueError("PAJ table columns changed")
            for offset, v in enumerate(values):
                if v == "n.a.":
                    value = None
                elif re.fullmatch(r"[\d,]+(?:\.\d+)?%?", v):
                    value = float(v.rstrip("%").replace(",", ""))
                else:
                    raise ValueError("PAJ quantity changed")
                last = end - timedelta(days=offset * 7)
                first = start - timedelta(days=offset * 7)
                r = record(
                    "PAJ",
                    "JP",
                    product,
                    metric,
                    last.strftime("%Y-%m"),
                    value,
                    unit,
                    definition,
                    scope=scope,
                    frequency="weekly",
                    period_kind="week",
                    personal_use_only=True,
                )
                r.update(
                    period=last.isoformat(),
                    period_start=first.isoformat(),
                    period_end=last.isoformat(),
                )
                rows.append(r)
    if not {
        "Crude Input(KL)",
        "Util. Rate against BPSD",
        "Util. Rate against BPCD",
        "Crude Oil",
    }.issubset(found):
        raise ValueError("PAJ core rows missing")
    return rows


def knoc(content):
    text = (
        content.decode("utf-8-sig")
        if content.startswith(b"\xef\xbb\xbf")
        else content.decode("cp949")
    )
    reader = csv.DictReader(io.StringIO(text))
    columns = {
        "휘발유": "gasoline",
        "등유": "other_kerosene",
        "경유": "diesel_gasoil",
        "납사": "naphtha",
        "항공유": "jet_kerosene",
        "LPG": "lpg",
        "합계": "total_petroleum_products",
    }
    if not {"년", *columns}.issubset(reader.fieldnames or []):
        raise ValueError("KNOC annual product columns changed")
    rows = []
    for d in reader:
        if not re.fullmatch(r"(19|20)\d{2}", d["년"]):
            raise ValueError("KNOC year changed")
        year = int(d["년"])
        for col, product in columns.items():
            value = d[col].strip()
            if value and not re.fullmatch(r"[\d,]+(?:\.\d+)?", value):
                raise ValueError("KNOC quantity changed")
            r = record(
                "KNOC",
                "KR",
                product,
                "consumption",
                f"{year}-12",
                float(value.replace(",", "")) if value else None,
                "천Bbl",
                "KNOC reported domestic petroleum product consumption, calendar-year totals in thousand barrels; blank means unreported. Separately licensed public-data portal file, not Petronet database content.",
                scope="knoc:annual_domestic_consumption",
                frequency="annual",
                period_kind="year",
            )
            r.update(
                period=str(year),
                period_start=f"{year}-01-01",
                period_end=f"{year}-12-31",
            )
            rows.append(r)
    if not rows:
        raise ValueError("KNOC annual file empty")
    return rows
