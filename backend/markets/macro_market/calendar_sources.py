"""Publisher adapters for the economic calendar. Calendar dates and timings are schedule evidence."""

from datetime import date, datetime, time, timezone, timedelta
import re
from calendar import month_abbr
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

BLS_EVENTS = {
    "cpi": ("us-cpi", "us-core-cpi"),
    "empsit": ("us-payrolls", "us-unemployment"),
}

# id, name, economy, category, importance, units, chart dashboard and catalog code.
DEFINITIONS = {
    "us-cpi": (
        "Consumer Price Index",
        "US",
        "Inflation",
        "High",
        "Percent, month over month",
        "inflation",
        "CPIAUCSL",
    ),
    "us-core-cpi": (
        "Core Consumer Price Index",
        "US",
        "Inflation",
        "High",
        "Percent, month over month",
        "inflation",
        "CPILFESL",
    ),
    "us-payrolls": (
        "Nonfarm payrolls",
        "US",
        "Labour",
        "High",
        "Thousands, month-over-month change",
        "employment",
        "PAYEMS",
    ),
    "us-unemployment": (
        "Unemployment rate",
        "US",
        "Labour",
        "High",
        "%",
        "employment",
        "UNRATE",
    ),
    "us-gdp": (
        "Real GDP",
        "US",
        "Growth",
        "High",
        "Percent, quarter over quarter at annual rate",
        "growth",
        "GDPC1",
    ),
    "us-pce": (
        "PCE price index",
        "US",
        "Inflation",
        "High",
        "Percent, month over month",
        "inflation",
        "PCEPI",
    ),
    "us-ism-manufacturing": (
        "ISM Manufacturing PMI",
        "US",
        "Activity",
        "High",
        "Index",
        "activity",
        None,
    ),
    "us-ism-services": (
        "ISM Services PMI",
        "US",
        "Activity",
        "High",
        "Index",
        "activity",
        None,
    ),
    "us-claims": (
        "Initial unemployment insurance claims",
        "US",
        "Labour",
        "High",
        "Claims",
        "employment",
        "ICSA",
    ),
    "us-retail": (
        "Retail and food services sales",
        "US",
        "Activity",
        "High",
        "Billions of Dollars",
        "activity",
        "RSAFS",
    ),
    "us-housing": (
        "Housing starts",
        "US",
        "Activity",
        "Medium",
        "Thousands, annual rate",
        "activity",
        "HOUST",
    ),
    "us-production": (
        "Industrial production",
        "US",
        "Activity",
        "Medium",
        "Index",
        "activity",
        "INDPRO",
    ),
    "ea-hicp-flash": (
        "Inflation flash estimate",
        "EA",
        "Inflation",
        "High",
        None,
        "inflation",
        "hicp",
    ),
    "ea-hicp": (
        "Harmonised inflation",
        "EA",
        "Inflation",
        "High",
        None,
        "inflation",
        "hicp",
    ),
    "ea-unemployment": (
        "Unemployment",
        "EA",
        "Labour",
        "High",
        None,
        "employment",
        "une_rt_m",
    ),
    "ea-gdp-flash": (
        "GDP flash estimate",
        "EA",
        "Growth",
        "High",
        None,
        "growth",
        "real_gdp",
    ),
    "ea-gdp": (
        "GDP and employment",
        "EA",
        "Growth",
        "High",
        None,
        "growth",
        "real_gdp",
    ),
    "ea-production": (
        "Industrial production",
        "EA",
        "Activity",
        "Medium",
        None,
        "activity",
        "sts_inpr_m",
    ),
    "ea-retail": (
        "Retail trade",
        "EA",
        "Activity",
        "Medium",
        None,
        "activity",
        "sts_trtu_m",
    ),
    "gb-cpi": (
        "Consumer price inflation",
        "GB",
        "Inflation",
        "High",
        None,
        "inflation",
        None,
    ),
    "gb-gdp": ("Monthly GDP", "GB", "Growth", "High", None, "growth", "NGDPRSAXDCGBQ"),
    "gb-labour": (
        "Labour market overview",
        "GB",
        "Labour",
        "High",
        None,
        "employment",
        "LRHUTTTTGBM156S",
    ),
    "cn-activity": (
        "National economic performance",
        "CN",
        "Activity",
        "High",
        None,
        "growth",
        None,
    ),
    "cn-cpi": (
        "Consumer Price Index",
        "CN",
        "Inflation",
        "High",
        None,
        "inflation",
        None,
    ),
    "cn-pmi": (
        "Official purchasing managers’ index",
        "CN",
        "Activity",
        "High",
        None,
        None,
        None,
    ),
    "cn-ppi": (
        "Industrial producer prices",
        "CN",
        "Inflation",
        "Medium",
        None,
        None,
        None,
    ),
    "jp-labour": (
        "Labour Force Survey",
        "JP",
        "Labour",
        "High",
        None,
        "employment",
        "LRHUTTTTJPM156S",
    ),
    "au-labour": (
        "Labour Force Survey",
        "AU",
        "Labour",
        "High",
        None,
        "employment",
        "LRHUTTTTAUM156S",
    ),
    "au-cpi": (
        "Consumer Price Index",
        "AU",
        "Inflation",
        "High",
        None,
        "inflation",
        None,
    ),
    "au-gdp": (
        "National accounts",
        "AU",
        "Growth",
        "High",
        None,
        "growth",
        "NGDPRSAXDCAUQ",
    ),
    "ca-cpi": (
        "Consumer Price Index",
        "CA",
        "Inflation",
        "High",
        None,
        "inflation",
        None,
    ),
    "ca-labour": (
        "Labour Force Survey",
        "CA",
        "Labour",
        "High",
        None,
        "employment",
        "LRHUTTTTCAM156S",
    ),
    "ca-gdp": (
        "GDP by industry",
        "CA",
        "Growth",
        "High",
        None,
        "growth",
        "NGDPRSAXDCCAQ",
    ),
    "ca-retail": ("Retail trade", "CA", "Activity", "Medium", None, None, None),
}
POLICY = {
    "us-fed": ("Federal Reserve (FOMC)", "US", "DFEDTARU"),
    "ea-ecb": ("European Central Bank", "EA", "ECBDFR"),
    "gb-boe": ("Bank of England (MPC)", "GB", "WS_CBPOL"),
    "jp-boj": ("Bank of Japan", "JP", "WS_CBPOL"),
    "ca-boc": ("Bank of Canada", "CA", "WS_CBPOL"),
    "au-rba": ("Reserve Bank of Australia", "AU", "WS_CBPOL"),
}
DEFINITIONS.update(
    {
        key: (
            name + " rate decision",
            economy,
            "Monetary policy",
            "High",
            "%",
            "rates",
            code,
        )
        for key, (name, economy, code) in POLICY.items()
    }
)
DEFINITIONS["us-fed-strategy"] = (
    "FOMC strategy meeting",
    "US",
    "Monetary policy",
    "Medium",
    None,
    None,
    None,
)

BLS = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA = "https://www.bea.gov/news/schedule/full"
EU = "https://ec.europa.eu/eurostat/news/euro-indicators/release-calendar"
EU_API = "https://ec.europa.eu/eurostat/o/calendars/eventsJson"
ONS = "https://www.ons.gov.uk/releasecalendar"
NBS = "https://www.stats.gov.cn/english/PressRelease/ReleaseCalendar/"
STATCAN = "https://www150.statcan.gc.ca/n1/dai-quo/ssi/homepage/schedule-key_indicators-eng.json"
JPLAB = "https://www.stat.go.jp/english/data/roudou/1543.htm"
ABS = {
    "au-labour": "https://www.abs.gov.au/statistics/labour/employment-and-unemployment/labour-force-australia",
    "au-cpi": "https://www.abs.gov.au/statistics/economy/price-indexes-and-inflation/consumer-price-index-australia",
    "au-gdp": "https://www.abs.gov.au/statistics/economy/national-accounts/australian-national-accounts-national-income-expenditure-and-product",
}
BANKS = {
    "us-fed": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "ea-ecb": "https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html",
    "gb-boe": "https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates",
    "ca-boc": "https://www.bankofcanada.ca/core-functions/monetary-policy/key-interest-rate/",
    "jp-boj": "https://www.boj.or.jp/en/mopo/mpmsche_minu/index.htm",
    "au-rba": "https://www.rba.gov.au/schedules-events/board-meeting-schedules.html",
}


CENSUS_CALENDAR = "https://www.census.gov/economic-indicators/calendar-listview"
DOL_CALENDAR = "https://oui.doleta.gov/unemploy/claims_arch.asp"


def census_schedule(content, url):
    for entry in html(content).select("tr"):
        cells = [words(cell) for cell in entry.find_all("td")]
        if len(cells) < 4:
            continue
        name, label, clock, reference = cells[:4]
        if name == "Advance Monthly Sales for Retail and Food Services":
            event = "us-retail"
        elif name.startswith("New Residential Construction (Building Permits,"):
            event = "us-housing"
        else:
            continue
        if not re.fullmatch(r"[A-Za-z]+ \d{1,2}, \d{4}", label):
            continue  # The publisher also lists suspended and TBD releases.
        release = datetime.strptime(label, "%B %d, %Y").date()
        yield row(
            event,
            release,
            "Census Bureau",
            url,
            clock=clock24(clock),
            zone="America/New_York",
            reference=reference,
        )


def census_fallback(year):
    # Transcribed from the Census annual calendar while automated access is denied.
    dates = {
        2026: ("2026-12-16", "2026-12-17", "November 2026"),
        2027: ("2027-01-15", "2027-01-20", "December 2026"),
    }
    if year in dates:
        retail, housing, reference = dates[year]
        for event, day in (("us-retail", retail), ("us-housing", housing)):
            yield row(
                event,
                day,
                "Census Bureau",
                census_calendar_url(year),
                clock="08:30",
                zone="America/New_York",
                reference=reference,
                tentative=True,
            )


def census_calendar_url(year):
    return CENSUS_CALENDAR + (
        "-2026.html" if year == 2026 else ".html" if year == 2027 else f"-{year}.html"
    )


def dol_schedule(content, now):
    doc = html(content)
    if not re.search(
        r"published each week on Thursday morning at 8:30", words(doc), re.I
    ):
        raise ValueError("Unrecognized DOL claims publication schedule")
    zone = "America/New_York"
    start = now.astimezone(ZoneInfo(zone)).date()
    end = start + timedelta(days=42)
    exceptions = set()
    for entry in doc.select("tr"):
        match = re.fullmatch(
            r"(?:Monday|Tuesday|Wednesday|Friday), ([A-Za-z]+ \d{1,2}, \d{4}) 8:30 AM E[DS]T",
            words(entry),
            re.I,
        )
        if match:
            shift = datetime.strptime(match[1], "%B %d, %Y").date()
            if start - timedelta(days=6) <= shift <= end:
                exceptions.add(shift)
    exceptional_weeks = {day.isocalendar()[:2] for day in exceptions}
    for day in sorted(
        exceptions
        | {
            start + timedelta(days=offset)
            for offset in range((3 - start.weekday()) % 7, 43, 7)
            if (start + timedelta(days=offset)).isocalendar()[:2]
            not in exceptional_weeks
        }
    ):
        if start <= day <= end:
            yield row(
                "us-claims",
                day,
                "U.S. Department of Labor",
                DOL_CALENDAR,
                clock="08:30",
                zone=zone,
                tentative=True,
            )


def local_at(day, clock, zone):
    return (
        datetime.combine(day, time.fromisoformat(clock), ZoneInfo(zone))
        .astimezone(timezone.utc)
        .isoformat()
    )


def row(
    event,
    day,
    source,
    url,
    *,
    clock=None,
    zone=None,
    reference=None,
    title=None,
    meeting=None,
    tentative=False,
    actual=None,
    previous=None,
):
    if isinstance(day, str):
        day = date.fromisoformat(day)
    return dict(
        event=event,
        date=str(day),
        scheduled_at=local_at(day, clock, zone) if clock else None,
        publisher_timezone=zone,
        reference=reference,
        title=title,
        meeting_start=str(meeting) if meeting else None,
        source=source,
        source_url=url,
        tentative=tentative,
        actual=actual,
        previous=previous,
    )


def html(content):
    return BeautifulSoup(content, "html.parser")


def words(element):
    return " ".join(element.stripped_strings).replace("\xa0", " ")


def month_day(value, year):
    month, day = value.split()
    return date(year, list(month_abbr).index(month[:3].title()), int(day))


def clock24(value):
    return datetime.strptime(value.upper().replace(" ", ""), "%I:%M%p").strftime(
        "%H:%M"
    )


def bls(content):
    if b"BEGIN:VCALENDAR" not in content:
        raise ValueError("Unexpected BLS calendar format")
    events = {
        "Consumer Price Index": BLS_EVENTS["cpi"],
        "Employment Situation": BLS_EVENTS["empsit"],
    }
    body = re.sub(r"\r?\n[ \t]", "", content.decode("utf-8-sig"))
    for entry in body.split("BEGIN:VEVENT")[1:]:
        summary = re.search(r"^SUMMARY:(.+)", entry, re.M)
        stamp = re.search(
            r"^DTSTART(?:;TZID=(America/New_York|US/Eastern))?:(\d{8}T\d{6})(Z?)\s*$",
            entry,
            re.M,
        )
        if not summary or not stamp:
            continue
        name = summary[1].strip()
        for prefix, ids in events.items():
            if not name.startswith(prefix):
                continue
            zone = "America/New_York"
            value = datetime.strptime(stamp[2], "%Y%m%dT%H%M%S")
            if stamp[3]:
                value = value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone))
            elif not stamp[1]:
                continue
            for event in ids:
                yield row(
                    event,
                    value.date(),
                    "BLS",
                    BLS,
                    clock=value.strftime("%H:%M"),
                    zone=zone,
                    reference=name[len(prefix) :].strip(" :-") or None,
                )


def bea(content, year):
    for entry in html(content).select("tr.scheduled-releases-type-press"):
        title = words(entry.select_one(".release-title"))
        if re.match(r"^(Gross Domestic Product, [1-4]|GDP \()", title, re.I):
            event = "us-gdp"
        elif title.startswith("Personal Income and Outlays"):
            event = "us-pce"
        else:
            continue
        day = month_day(words(entry.select_one(".release-date")), year)
        link = entry.select_one("a[href]")
        yield row(
            event,
            day,
            "BEA",
            urljoin(BEA, link["href"]) if link else BEA,
            clock=clock24(words(entry.select_one(".scheduled-date small"))),
            zone="America/New_York",
            title=title,
        )


def eurostat(payload):
    rules = {
        "flash estimate inflation": "ea-hicp-flash",
        "inflation": "ea-hicp",
        "unemployment": "ea-unemployment",
        "preliminary flash estimate": "ea-gdp-flash",
        "gdp main aggregates": "ea-gdp",
        "industrial production": "ea-production",
        "retail trade": "ea-retail",
    }
    for item in payload:
        name = item["title"].casefold()
        for prefix, event in rules.items():
            if name.startswith(prefix):
                # FullCalendar marks these records all-day. Its internal time is not a release timestamp.
                yield row(
                    event,
                    item["start"][:10],
                    "Eurostat",
                    EU,
                    zone="Europe/Luxembourg",
                    reference=item.get("period") or None,
                    title=item["title"],
                    tentative=bool(item.get("preliminary")),
                )
                break


def ons(content):
    rules = {
        "consumer price inflation, uk:": "gb-cpi",
        "gdp monthly estimate, uk:": "gb-gdp",
        "labour market overview, uk:": "gb-labour",
    }
    for item in html(content).select("a[data-gtm-release-date]"):
        title = words(item)
        key, sep, reference = title.partition(":")
        event = rules.get((key + sep).casefold())
        if not event or title.casefold().endswith((" time series", " data")):
            continue
        clock = item.get("data-gtm-release-time") or None
        yield row(
            event,
            datetime.strptime(item["data-gtm-release-date"], "%Y%m%d").date(),
            "ONS",
            urljoin(ONS, item["href"]),
            clock=clock,
            zone="Europe/London",
            reference=reference.strip(),
            tentative="Provisional" in words(item.parent),
        )


def statcan(payload):
    titles = {
        "consumer price index": "ca-cpi",
        "labour force survey": "ca-labour",
        "gross domestic product by industry": "ca-gdp",
        "retail trade": "ca-retail",
    }
    for item in payload:
        if event := titles.get(item["title"].casefold()):
            yield row(
                event,
                item["date"][:10],
                "Statistics Canada",
                urljoin(STATCAN, item["url"])
                if item.get("url")
                else "https://www150.statcan.gc.ca/n1/dai-quo/cal1-eng.htm",
                clock="08:30",
                zone="America/Toronto",
                reference=item.get("description") or None,
            )


def nbs_years(content):
    for item in html(content).select("a[title][href]"):
        if match := re.fullmatch(
            r"Regular Press Release Calendar of NBS in (\d{4})", item["title"]
        ):
            yield int(match[1]), urljoin(NBS, item["href"])


def nbs(content, year, url):
    rules = (
        "National Economic Performance",
        "Monthly Report on Consumer Price Index",
        "Monthly Report on Purchasing Managers",
        "Monthly Report on Industrial Producer Price Index",
    )
    ids = ("cn-activity", "cn-cpi", "cn-pmi", "cn-ppi")
    for table in html(content).select("table"):
        for entry in table.select("tr"):
            cells = entry.find_all("td", recursive=False)
            if len(cells) != 14:
                continue
            title = words(cells[1])
            event = next(
                (
                    event
                    for prefix, event in zip(rules, ids)
                    if title.startswith(prefix)
                ),
                None,
            )
            if not event:
                continue
            next_row = entry.find_next_sibling("tr")
            times = (
                iter(words(cell) for cell in next_row.find_all("td", recursive=False))
                if next_row
                else iter(())
            )
            for month, cell in enumerate(cells[2:], 1):
                value = words(cell)
                days = re.findall(r"(\d{1,2})\s*/\s*[A-Za-z]+", value)
                if not days:
                    continue
                following = next(times, "")
                clocks = re.findall(r"\b\d{1,2}:\d{2}\b", value)
                if (
                    not clocks
                    and re.fullmatch(r"\d{1,2}:\d{2}", following)
                    and len(days) == 1
                ):
                    clocks = [following]
                for index, day in enumerate(days):
                    clock = clocks[index].zfill(5) if len(days) == len(clocks) else None
                    yield row(
                        event,
                        date(year, month, int(day)),
                        "China NBS",
                        url,
                        zone="Asia/Shanghai",
                        clock=clock,
                        tentative=True,
                    )


def jp_labour(content):
    year = None
    for entry in html(content).select("tr"):
        cells = entry.find_all("td", recursive=False)
        if len(cells) != 4:
            continue
        reference, scheduled = words(cells[0]), words(cells[1])
        if match := re.fullmatch(r"([A-Za-z]+\s+\d+)(?:,\s*(\d{4}))?", scheduled):
            year = int(match[2]) if match[2] else year
            if year:
                yield row(
                    "jp-labour",
                    month_day(match[1], year),
                    "Statistics Bureau of Japan",
                    JPLAB,
                    zone="Asia/Tokyo",
                    clock="08:30",
                    reference=reference.split(",")[0],
                )


def abs_releases(content, event, url):
    doc = html(content)
    for entry in doc.select(".views-row"):
        text = words(entry)
        match = re.search(
            r"Release date (\d{1,2}/\d{1,2}/\d{4})\s+(\d{1,2}:\d{2}[ap]m)\s+AE[DS]T",
            text,
        )
        if match:
            yield row(
                event,
                datetime.strptime(match[1], "%d/%m/%Y").date(),
                "ABS",
                url,
                clock=clock24(match[2]),
                zone="Australia/Sydney",
                reference=text[: match.start()].strip(),
            )


def fed(content):
    url = BANKS["us-fed"]
    for panel in html(content).select(".panel-default"):
        heading = panel.select_one(".panel-heading")
        year = (
            re.fullmatch(r"(\d{4}) FOMC Meetings", words(heading)) if heading else None
        )
        if not year:
            continue
        for item in panel.select(".fomc-meeting"):
            months = words(item.select_one(".fomc-meeting__month")).split("/")
            days = (
                words(item.select_one(".fomc-meeting__date"))
                .replace("*", "")
                .split("-")
            )
            if not all(re.fullmatch(r"\d{1,2}", day) for day in days):
                continue
            start = month_day(f"{months[0]} {days[0]}", int(year[1]))
            end = month_day(f"{months[-1]} {days[-1]}", int(year[1]))
            link = item.select_one(
                'a[href^="/newsevents/pressreleases/monetary"][href$="a.htm"]'
            )
            strategy = (
                "strategy" in words(item).casefold() or end.isoformat() == "2027-10-27"
            )
            yield row(
                "us-fed-strategy" if strategy else "us-fed",
                end,
                "Federal Reserve",
                urljoin(url, link["href"]) if link else url,
                zone="America/New_York",
                meeting=start,
                clock="14:00" if len(days) == 2 and not strategy else None,
                tentative=not link,
            )


def ecb(content):
    url = BANKS["ea-ecb"]
    meeting_start = None
    for term in html(content).select("main dt"):
        value = term.find_next_sibling("dd")
        if (
            value is None
            or "non-monetary" in words(value).lower()
            or "monetary policy meeting" not in words(value).lower()
        ):
            continue
        day = datetime.strptime(words(term), "%d/%m/%Y").date()
        if "(Day 1)" in words(value):
            meeting_start = day
        elif "(Day 2)" in words(value):
            yield row(
                "ea-ecb",
                day,
                "ECB",
                url,
                zone="Europe/Berlin",
                clock="14:15",
                meeting=meeting_start
                if meeting_start and (day - meeting_start).days == 1
                else None,
            )


# Official MPC calendar transcribed as a fallback for the publisher's blocking response.
BOE_DATES = (
    "2026-02-05 2026-03-19 2026-04-30 2026-06-18 2026-07-30 2026-09-17 2026-11-05 2026-12-17 "
    "2027-02-04 2027-03-18 2027-04-29 2027-06-17 2027-07-29 2027-09-16 2027-11-04 2027-12-16"
).split()


def boe(content=None):
    if content is None:
        days = BOE_DATES
    else:
        days = []
        for heading in html(content).select("h2, h3"):
            if not (year := re.fullmatch(r"(\d{4}) confirmed dates", words(heading))):
                continue
            for entry in heading.find_next("table").select("tr"):
                cells = entry.find_all("td")
                if cells and (
                    match := re.search(r"(\d{1,2})\s+([A-Za-z]+)", words(cells[0]))
                ):
                    days.append(str(month_day(f"{match[2]} {match[1]}", int(year[1]))))
    for day in days:
        yield row(
            "gb-boe",
            day,
            "Bank of England",
            BANKS["gb-boe"],
            clock="12:00",
            zone="Europe/London",
        )


def boc(content):
    url = BANKS["ca-boc"]
    doc = html(content)
    scheduled = {}
    for table in doc.select("table"):
        caption = table.find("caption")
        if not caption or not (
            year := re.fullmatch(r"Schedule for (\d{4})", words(caption))
        ):
            continue
        for entry in table.select("tr"):
            cells = entry.find_all("td")
            if len(cells) >= 2 and "Interest rate announcement" in words(cells[1]):
                day = str(month_day(words(cells[0]), int(year[1])))
                link = cells[1].select_one('a[href*="fad-press-release"]')
                scheduled[day] = urljoin(url, link["href"]) if link else url
    actuals = {}
    for cell in doc.select("th[data-date]"):
        rates = cell.parent.find_all("td")
        if len(rates) != 2 or not re.fullmatch(r"\d+\.\d+", words(rates[0])):
            continue
        actual = float(words(rates[0]))
        try:
            change = float(words(rates[1]).replace("−", "-"))
        except ValueError:
            change = 0 if words(rates[1]) == "---" else None
        actuals[cell["data-date"]] = (
            actual,
            round(actual - change, 4) if change is not None else None,
        )
    for day in sorted(scheduled.keys() | actuals.keys()):
        actual, previous = actuals.get(day, (None, None))
        yield row(
            "ca-boc",
            day,
            "Bank of Canada",
            scheduled.get(day, url),
            zone="America/Toronto",
            clock="09:45" if day in scheduled else None,
            actual=actual,
            previous=previous,
        )


def boj(content):
    url = BANKS["jp-boj"]
    for heading in html(content).select("h2[id^=p]"):
        if not re.fullmatch(r"\d{4}", words(heading)):
            continue
        table = heading.find_next("table")
        if "Date of MPM" not in words(table):
            continue
        for entry in table.select("tbody tr"):
            cells = entry.find_all("td", recursive=False)
            if len(cells) != 4:
                continue
            value = re.sub(r"\([^)]*\)|\[.*\]", "", words(cells[0])).strip()
            if not (
                match := re.fullmatch(
                    r"([A-Za-z]+)\.?\s+(\d{1,2})(?:\s*,\s*(?:([A-Za-z]+)\.?\s+)?(\d{1,2}))?",
                    value,
                )
            ):
                continue
            year = int(words(heading))
            start = datetime.strptime(
                f"{match[1][:3]} {match[2]} {year}", "%b %d %Y"
            ).date()
            end = datetime.strptime(
                f"{(match[3] or match[1])[:3]} {match[4] or match[2]} {year}",
                "%b %d %Y",
            ).date()
            link = cells[0].select_one("a[href]")
            yield row(
                "jp-boj",
                end,
                "Bank of Japan",
                urljoin(url, link["href"]) if link else url,
                zone="Asia/Tokyo",
                meeting=start,
            )


def rba(content):
    url = BANKS["au-rba"]
    for table in html(content).select("table"):
        caption = table.find("caption")
        if not caption or not (
            year := re.fullmatch(r"Board meeting schedule (\d{4})", words(caption))
        ):
            continue
        for entry in table.select("tr"):
            cells = entry.find_all("td")
            if not cells or not (
                span := re.fullmatch(
                    r"(\d{1,2})(?: ([A-Za-z]+))?\s*[–-]\s*(\d{1,2}) ([A-Za-z]+)",
                    words(cells[0]),
                )
            ):
                continue
            start = month_day(f"{span[2] or span[4]} {span[1]}", int(year[1]))
            day = month_day(f"{span[4]} {span[3]}", int(year[1]))
            yield row(
                "au-rba",
                day,
                "RBA",
                url,
                clock="14:30",
                zone="Australia/Sydney",
                meeting=start,
            )


def bls_fallback():
    """Publisher-verified dates while the ICS endpoint returns an access error."""
    entries = {
        "cpi": (
            BLS_EVENTS["cpi"],
            ("2026-12-10", "2027-01-13", "2027-02-11", "2027-03-10"),
        ),
        "empsit": (BLS_EVENTS["empsit"], ("2026-12-04", "2027-01-08", "2027-02-05")),
    }
    for slug, (events, days) in entries.items():
        url = f"https://www.bls.gov/schedule/news_release/{slug}.htm"
        for day in days:
            for event in events:
                yield row(
                    event,
                    day,
                    "BLS",
                    url,
                    zone="America/New_York",
                    clock="08:30",
                    tentative=True,
                )


def fed_statement(content, release):
    # The upper end matches DFEDTARU. Accept decimal values and the Fed's mixed fractions.
    from fractions import Fraction

    doc = html(content)
    text = words(doc)
    release = dict(release, tentative=False)
    if stamp := re.search(r"For release at (\d{1,2}:\d{2} [ap]\.m\.)", text, re.I):
        release.update(
            released_at=local_at(
                date.fromisoformat(release["date"]),
                clock24(stamp[1].replace(".", "")),
                "America/New_York",
            ),
            release_url=release["source_url"],
        )
    rate = r"(?:\d+-\d+/\d+|\d+(?:\.\d+)?)"
    patterns = (
        rf"target range for the federal funds rate (?:at|to|by [^.]*?\s+to) {rate} to ({rate}) percent",
        rf"federal funds rate in a target range of {rate} to ({rate}) percent",
    )
    for pattern in patterns:
        if result := re.search(pattern, text, re.IGNORECASE):
            parts = result[1].split("-")
            actual = sum(float(Fraction(part)) for part in parts)
            return {
                **release,
                "actual": actual,
                "value_unit": "% · upper target bound",
                "tentative": False,
            }
    return release


def bls_archive(content, slug):
    url = f"https://www.bls.gov/bls/news-release/{slug}.htm"
    for link in html(content).select("a[href]"):
        if match := re.search(
            rf"/news\.release/archives/{slug}_(\d{{8}})\.htm$", link["href"]
        ):
            yield (
                datetime.strptime(match[1], "%m%d%Y").date(),
                urljoin(url, link["href"]),
            )


def embargo_time(content, day):
    """Time stated in the actual press release. Require its printed date and US Eastern zone."""
    text = words(html(content))
    match = re.search(
        r"(?:embargoed until(?: release at)?)\s+(\d{1,2}:\d{2}\s*[ap]\.m\.)\s*"
        r"\(?E(?:[DS])?T\)?\s*,?\s*(?:\w+,\s*)?([A-Za-z]+\s+\d{1,2},\s*\d{4})",
        text[:4500],
        re.I,
    )
    if match and datetime.strptime(match[2], "%B %d, %Y").date() == day:
        return local_at(day, clock24(match[1].replace(".", "")), "America/New_York")
    return None


ISM = "https://www.ismworld.org/supply-management-news-and-reports/reports/rob-report-calendar"
ECB_DECISIONS = "https://www.ecb.europa.eu/press/govcdec/mopo/html/index.en.html"


def ecb_decisions(content):
    """Release links paired with the ECB's official announcement regime from 21 July 2022."""
    for link in html(content).select("a[href]"):
        if not re.fullmatch(r"Monetary policy decisions", words(link), re.I):
            continue
        if not (match := re.search(r"/ecb\.mp(\d{6})~[^/]+\.en\.html$", link["href"])):
            continue
        day = datetime.strptime(match[1], "%y%m%d").date()
        if day < date(2022, 7, 21):
            continue
        url = urljoin(ECB_DECISIONS, link["href"])
        release = row("ea-ecb", day, "ECB", url, clock="14:15", zone="Europe/Berlin")
        yield dict(release, released_at=release["scheduled_at"], release_url=url)


def bls_published_fallback():
    """Verified embargo times transcribed from the published release PDFs."""
    for group, day, url in (
        (
            "cpi",
            date(2026, 12, 10),
            "https://www.bls.gov/news.release/archives/cpi_12102026.pdf",
        ),
        (
            "empsit",
            date(2026, 12, 4),
            "https://www.bls.gov/news.release/archives/empsit_12042026.pdf",
        ),
    ):
        for event in BLS_EVENTS[group]:
            release = row(
                event, day, "BLS", url, zone="America/New_York", clock="08:30"
            )
            yield dict(release, released_at=release["scheduled_at"], release_url=url)


G17_DATES = "https://www.federalreserve.gov/releases/g17/release_dates.htm"


def g17_dates(content):
    dates = set()
    for block in html(content).select("pre"):
        for match in re.finditer(
            r"(?m)^[A-Za-z]+ +\d{4} +([0-9]+-[A-Za-z]+-\d{4})[ \t]*$", block.get_text()
        ):
            dates.add(datetime.strptime(match[1], "%d-%B-%Y").date())
    for day in sorted(dates):
        yield row(
            "us-production",
            day,
            "Federal Reserve Board",
            G17_DATES,
            zone="America/New_York",
        )


def g17_published(content, release, url):
    """Read the preliminary total index and previous reading from a dated release."""
    doc = html(content)
    day = date.fromisoformat(release["date"])
    if not any(
        words(element) == f"Release Date: {day:%B} {day.day}, {day.year}"
        for element in doc.select(".dates")
    ):
        return None
    for table in doc.select("table"):
        lines = [
            [words(cell) for cell in tr.find_all(["th", "td"], recursive=False)]
            for tr in table.select("tr")
        ]
        if not lines or len(lines[0]) < 2 or lines[0][0] != "Industrial production":
            continue
        base = re.fullmatch(r"(\d{4})\s*=\s*100", lines[0][1])
        headline = next(
            (line for line in lines if line and line[0] == "Total index"), []
        )
        header = next(
            (line for line in lines if any("[p]" in cell for cell in line)), []
        )
        prelim = next((i for i, cell in enumerate(header) if "[p]" in cell), None)
        if not base or prelim is None or not 1 <= prelim < len(headline) - 1:
            return None
        reference = day.replace(day=1) - timedelta(days=1)
        if not header[prelim].startswith(reference.strftime("%b")):
            return None
        try:
            actual, previous = float(headline[prelim + 1]), float(headline[prelim])
        except ValueError:
            return None
        return dict(
            release,
            actual=actual,
            previous=previous,
            reference=str(reference.replace(day=1)),
            actual_basis="Publisher first release",
            value_date=str(day),
            value_unit=f"Index {base[1]}=100",
            release_url=url,
            source_url=url,
        )
    return None


def bea_published(content, release):
    stamp = embargo_time(content, date.fromisoformat(release["date"]))
    if not stamp:
        return None
    result = dict(
        release,
        released_at=stamp,
        release_url=release["source_url"],
        scheduled_at=stamp,
    )
    if release["event"] == "us-pce":
        doc = html(content)
        for table in doc.select("table"):
            if not re.search(
                r"Percent change from preceding month", words(table), re.I
            ):
                continue
            for line in table.select("tr"):
                cells = [words(cell) for cell in line.find_all(["td", "th"])]
                if (
                    len(cells) >= 2
                    and cells[0] == "PCE price index"
                    and re.fullmatch(r"[-−+]?\d+\.\d+", cells[-1])
                ):
                    result.update(
                        actual=float(cells[-1].replace("−", "-")),
                        value_unit="% · month over month",
                        actual_basis="Publisher first release",
                    )
                    return result
    return result


def ism_schedule(dates):
    """Build release rows from the operator's published schedule records."""
    for year_text, pairs in dates.items():
        year = int(year_text)
        url = ISM + "?date=2026-10-23" if year == 2026 else ISM
        for event, days in zip(("us-ism-manufacturing", "us-ism-services"), pairs):
            for month, day in enumerate(days, 1):
                yield row(
                    event,
                    date(year, month, day),
                    "ISM",
                    url,
                    zone="America/New_York",
                    clock="10:00",
                )


def ism_published(releases):
    """Build first-release rows from the operator's timestamped press-wire records."""
    wire = "https://www.prnewswire.com/news-releases/"
    for kind, day, value, slug in releases:
        release = row(
            f"us-ism-{kind}",
            day,
            "ISM",
            wire + slug,
            zone="America/New_York",
            clock="10:00",
            actual=value,
        )
        yield dict(
            release,
            released_at=release["scheduled_at"],
            release_url=wire + slug,
            value_unit="Index",
            actual_basis="Publisher first release",
        )
