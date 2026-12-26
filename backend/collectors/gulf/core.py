"""BSEE report parsing and conservative, report-bounded disruption estimates."""

from datetime import date, datetime, timedelta, timezone
import re
from urllib.parse import urljoin
from bs4 import BeautifulSoup

BSEE = "https://www.bsee.gov/"
INDEX = BSEE + "resources-tools/planning-preparedness/hurricane/hurricane-history"
NHC_CURRENT = "https://www.nhc.noaa.gov/CurrentStorms.json"
NUMBER = r"[+-]?\d[\d,]*(?:\.\d+)?"


def body(html):
    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one("article")
    if article is None:
        raise ValueError("Missing official article")
    return article


def discover(html):
    article = body(html)
    reports, seasons = {}, []
    for block in article.select("div[id]"):
        if not re.fullmatch(r"20\d{2}", block["id"]):
            continue
        year = int(block["id"])
        seasons.append(
            dict(
                year=year,
                statement="no_significant_impact"
                if "No storms with significant impact"
                in block.get_text(" ", strip=True)
                else "reports_published",
            )
        )
        for heading in block.find_all(["h2", "h3", "h4"]):
            button = heading.find("button")
            if not button:
                continue
            group = block.find(id=button.get("aria-controls"))
            if group is None:
                continue
            name = (
                re.sub(
                    r"^(Hurricane|Tropical Storm|Tropical Depression)\s+",
                    "",
                    button.get_text(" ", strip=True),
                    flags=re.I,
                )
                .strip()
                .title()
            )
            for link in group.select("a[href]"):
                href = link["href"]
                # Official archive contains this malformed relative newsroom URL.
                if href.startswith("http://newsroom/"):
                    href = "/newsroom/" + href[len("http://newsroom/") :]
                url = urljoin(BSEE, href)
                if not url.startswith(BSEE):
                    continue
                # Multiple storm headings can point to the same region-wide report.
                if url in reports:
                    reports[url]["related_events"].append(
                        f"{year}-{name.lower().replace(' ', '-')}"
                    )
                    continue
                label = (
                    link.find_parent("li").get_text(" ", strip=True)
                    if link.find_parent("li")
                    else link.get_text(" ", strip=True)
                )
                stamp = re.search(r"([A-Za-z]+\.?\s+\d{1,2},?\s+20\d{2})", label)
                archive_date = None
                if stamp:
                    normalized = stamp[1].replace(".", "").replace(",", "")
                    normalized = re.sub(r"^Sept ", "Sep ", normalized)
                    for fmt in ("%B %d %Y", "%b %d %Y"):
                        try:
                            archive_date = (
                                datetime.strptime(normalized, fmt).date().isoformat()
                            )
                            break
                        except ValueError:
                            pass
                reports[url] = dict(
                    archive_published_date=archive_date,
                    source_url=url,
                    event_id=f"{year}-{name.lower().replace(' ', '-')}",
                    event_name=name,
                    season=year,
                    related_events=[],
                    title=link.get_text(" ", strip=True),
                )
    if not reports:
        raise ValueError("BSEE archive has no recognized report links")
    return list(reports.values()), seasons


def value(text):
    found = re.search(NUMBER, text)
    return float(found[0].replace(",", "")) if found else None


def parse_report(html, item):
    soup = BeautifulSoup(html, "html.parser")
    article = body(html)
    date_node = article.select_one(".field--name-field-release-date")
    page_date = (
        datetime.strptime(date_node.get_text(" ", strip=True), "%A, %B %d, %Y")
        .date()
        .isoformat()
        if date_node
        else None
    )
    archive_date = item.get("archive_published_date")
    if page_date and archive_date != page_date:
        matching = next(
            (
                r
                for r in item.get("archive_conflicts", [])
                if r.get("archive_published_date") == page_date
            ),
            None,
        )
        if matching:
            item = dict(matching, newsroom_conflicts=[item])
            archive_date = page_date
    if archive_date and page_date and archive_date != page_date:
        raise ValueError(
            f"Archive/page publication date mismatch: {archive_date} / {page_date}; possible reused URL"
        )
    published = archive_date or page_date
    if published is None:
        raise ValueError("Publication date unavailable")
    title = soup.find("h1")
    text = (
        (title.get_text(" ", strip=True) if title else item["title"])
        + " "
        + article.get_text(" ", strip=True)
    )
    report = dict(
        item,
        title=title.get_text(" ", strip=True) if title else item["title"],
        published_date=published,
        page_published_date=page_date,
        publication_date_basis="official_archive" if archive_date else "release_page",
        oil_bpd=None,
        oil_pct=None,
        gas_mmcf_d=None,
        gas_pct=None,
        platforms_evacuated=None,
        platforms_pct=None,
        production_kind="reported_estimate",
        evacuation_kind="operator_reported_observation",
        final_report=bool(
            re.search(
                r"\bfinal\b",
                title.get_text(" ", strip=True) if title else item["title"],
                re.I,
            )
        ),
    )
    canonical = soup.select_one("link[rel=canonical]")
    report["canonical_url"] = (
        canonical.get("href")
        if canonical and canonical.get("href", "").startswith(BSEE)
        else item["source_url"]
    )
    report["report_date"] = published
    # Some migrated releases retain the original report date in their title.
    title_date = re.search(
        r"([A-Za-z]+)\.?\s+(\d{1,2})[,]?\s+(20\d{2})", report["title"]
    )
    if title_date:
        stamp = " ".join(title_date.groups()).replace("Sept ", "Sep ")
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                report["report_date"] = datetime.strptime(stamp, fmt).date().isoformat()
                break
            except ValueError:
                pass
    if re.search(r"Gustav.*(?:Hurricane[ _/-]*)?Ike", report["title"], re.I):
        report.update(
            event_id="2008-gustav-ike", event_name="Gustav / Ike", season=2008
        )
    for row in article.select("tr"):
        cells = [
            c.get_text(" ", strip=True)
            for c in row.find_all(["td", "th"], recursive=False)
        ]
        if len(cells) < 2:
            continue
        label = cells[0].lower()
        if "oil" in label and ("bopd" in label or "bpd" in label) and "shut" in label:
            key = "oil"
        elif (
            "gas" in label
            and any(unit in label for unit in ("mcfd", "mcf/d", "bcfd", "bcf/d"))
            and "shut" in label
        ):
            key = "gas"
        elif "platform" in label and "evacuat" in label:
            key = "platforms"
        else:
            continue
        total_column = 1
        if len(cells) > 3:
            header = next(
                (
                    h
                    for h in row.find_parent("table").select("tr")
                    if any(
                        c.get_text(" ", strip=True).lower() == "total"
                        for c in h.find_all(["td", "th"], recursive=False)
                    )
                ),
                None,
            )
            if header is None:
                raise ValueError(
                    "Multi-district table has no recognized regional Total column"
                )
            headings = [
                c.get_text(" ", strip=True).lower()
                for c in header.find_all(["td", "th"], recursive=False)
            ]
            total_column = headings.index("total")
            if total_column >= len(cells):
                raise ValueError("Regional Total column missing in shutdown row")
        n = value(cells[total_column])
        if key == "gas":
            report["gas_reported_value"] = n
            if "bcf" in label:
                report["gas_reported_unit"] = "Bcf/day"
                n = n * 1000 if n is not None else None
            elif "mmcf" in label:
                report["gas_reported_unit"] = "MMcf/day"
            else:
                report["gas_reported_unit"] = "Mcf/day"
                n = n / 1000 if n is not None else None
        report[
            dict(oil="oil_bpd", gas="gas_mmcf_d", platforms="platforms_evacuated")[key]
        ] = n
        if len(cells) == 3 and (
            "%" in cells[2]
            or "percentage"
            in row.find_parent("table").get_text(" ", strip=True).lower()
        ):
            report[key + "_pct"] = value(cells[2])
    # Some older releases publish percentages in prose, with no numerical table.
    pct = re.search(
        r"("
        + NUMBER
        + r")\s*(?:%|percent) of (?:the )?(?:current )?oil production.*?("
        + NUMBER
        + r")\s*(?:%|percent) of (?:the )?(?:current )?(?:natural )?gas production",
        text,
        re.I,
    )
    if pct:
        report["oil_pct"], report["gas_pct"] = [
            float(v.replace(",", "")) for v in pct.groups()
        ]
    if all(
        report[k] is None
        for k in ("oil_bpd", "oil_pct", "gas_pct", "platforms_evacuated")
    ):
        raise ValueError(
            "No recognized shutdown statistics; retained as unparsed discovery"
        )
    # Preserve actual operator survey timestamp separately from publication date.
    survey = re.search(
        r"as of\s+(\d{1,2}):(\d{2})\s*([ap])\.?m\.?\s*(CDT|CST|EDT|EST)\s*today",
        text,
        re.I,
    )
    report["survey_at"] = None
    if survey:
        hour, minute, ampm, zone = survey.groups()
        offset = {"CDT": -5, "CST": -6, "EDT": -4, "EST": -5}[zone.upper()]
        local = datetime.fromisoformat(report["report_date"]).replace(
            hour=int(hour) % 12 + (12 if ampm.lower() == "p" else 0),
            minute=int(minute),
            tzinfo=timezone(timedelta(hours=offset)),
        )
        report["survey_at"] = local.astimezone(timezone.utc).isoformat()
    report["recovery_notes"] = [
        p.get_text(" ", strip=True)
        for p in article.select("p")
        if re.search(
            r"back on ?line|resum|restor|return.*normal|inspected|restart|recovery",
            p.get_text(),
            re.I,
        )
    ]
    validate_report(report)
    return report


def validate_report(report):
    import math

    date.fromisoformat(report["published_date"])
    for k in (
        "oil_bpd",
        "oil_pct",
        "gas_mmcf_d",
        "gas_pct",
        "platforms_evacuated",
        "platforms_pct",
    ):
        n = report[k]
        if n is not None and (
            not math.isfinite(n) or n < 0 or (k.endswith("_pct") and n > 100)
        ):
            raise ValueError(f"Invalid BSEE {k}")


def analyze(reports, today, bsee_ok=True, as_of=None):
    groups = {}
    for r in reports:
        if r["published_date"] <= today.isoformat():
            groups.setdefault(r["event_id"], []).append(r)
    events = []
    for eid, rows in groups.items():
        # At most one regional rate per event/date, latest available survey wins.
        daily = {
            r.get("report_date", r["published_date"]): r
            for r in sorted(
                rows,
                key=lambda r: (
                    r.get("survey_at") or r["published_date"],
                    r["source_url"],
                ),
            )
        }
        rows = sorted(
            daily.values(), key=lambda r: r.get("report_date", r["published_date"])
        )
        intervals, gaps = [], []
        for a, b in zip(rows, rows[1:]):
            start, end = a.get("survey_at"), b.get("survey_at")
            a_date, b_date = (
                a.get("report_date", a["published_date"]),
                b.get("report_date", b["published_date"]),
            )
            if start and end:
                days = (
                    datetime.fromisoformat(end) - datetime.fromisoformat(start)
                ).total_seconds() / 86400
            else:
                days = (date.fromisoformat(b_date) - date.fromisoformat(a_date)).days
            # Do not bridge missing daily reports or unknown rates. No extrapolation.
            calendar_days = (
                date.fromisoformat(b_date) - date.fromisoformat(a_date)
            ).days
            if (
                calendar_days == 1
                and 0 < days <= 1.5
                and a["oil_bpd"] is not None
                and b["oil_bpd"] is not None
            ):
                intervals.append(
                    dict(
                        start=start if start and end else a_date,
                        end=end if start and end else b_date,
                        days=days,
                        barrel_days=(a["oil_bpd"] + b["oil_bpd"]) / 2 * days,
                        time_basis="survey_timestamp"
                        if start and end
                        else "report_date",
                        source_urls=[a["source_url"], b["source_url"]],
                    )
                )
            else:
                gaps.append(dict(start=a_date, end=b_date))
        latest = rows[-1]
        previous = rows[-2] if len(rows) > 1 else None
        rates = [r["oil_bpd"] for r in rows if r["oil_bpd"] is not None]
        peak = max(rates) if rates else None
        changes = {
            k: latest[k] - previous[k]
            if previous and latest[k] is not None and previous[k] is not None
            else None
            for k in (
                "oil_bpd",
                "gas_mmcf_d",
                "oil_pct",
                "gas_pct",
                "platforms_evacuated",
                "platforms_pct",
            )
        }
        delta = (
            latest["oil_bpd"] - previous["oil_bpd"]
            if previous
            and latest["oil_bpd"] is not None
            and previous["oil_bpd"] is not None
            else None
        )
        recovery = (
            (1 - latest["oil_bpd"] / peak) * 100
            if peak and latest["oil_bpd"] is not None
            else None
        )
        events.append(
            dict(
                id=eid,
                name=latest["event_name"],
                season=latest["season"],
                reports=rows,
                latest=latest,
                peak_oil_bpd=peak,
                change_oil_bpd=delta,
                changes=changes,
                previous_report_date=previous["published_date"] if previous else None,
                recovery_from_peak_pct=recovery,
                accumulated_barrel_days=sum(i["barrel_days"] for i in intervals)
                if intervals
                else None,
                intervals=intervals,
                gaps=gaps,
                documented_days=sum(i["days"] for i in intervals),
            )
        )
    events.sort(
        key=lambda e: (
            e["latest"].get("report_date", e["latest"]["published_date"]),
            e["latest"].get("survey_at") or "",
            e["latest"]["published_date"],
            e["id"],
        ),
        reverse=True,
    )
    latest = events[0]["latest"] if events else None
    clock = (
        datetime.fromisoformat(as_of)
        if as_of
        else datetime.combine(today, datetime.max.time(), tzinfo=timezone.utc)
    )
    observed_at = (
        datetime.fromisoformat(
            latest.get("survey_at")
            or latest.get("report_date", latest["published_date"]) + "T00:00:00+00:00"
        )
        if latest
        else None
    )
    fresh = bool(
        observed_at and 0 <= (clock - observed_at).total_seconds() <= 48 * 3600
    )
    current = (
        latest["oil_bpd"]
        if latest and fresh and bsee_ok and not latest["final_report"]
        else None
    )
    return dict(
        events=events,
        latest_report=latest,
        current_estimated_oil_bpd=current,
        production_freshness="fresh" if fresh else "stale" if latest else "unavailable",
        current_status="reported_estimate" if current is not None else "unknown",
        methodology=(
            "Trapezoidal estimate between consecutive reports at most 36 hours apart; survey times "
            "where published, otherwise report dates (publication dates unless an original report date "
            "is explicit). No extension before first or after last report; gaps excluded. Regional "
            "reports are never summed across storms. Final does not mean zero."
        ),
    )


def in_gulf(lat, lon):
    return (
        lat is not None and lon is not None and 18 <= lat <= 31.5 and -98 <= lon <= -80
    )


def forecast_points(text, issuance):
    """NHC forecast/advisory coordinate rows; resolve day across month/year boundary."""
    issued = datetime.fromisoformat(issuance.replace("Z", "+00:00"))
    points = []
    for day, hm, lat, ns, lon, ew in re.findall(
        r"(?:FORECAST VALID|OUTLOOK VALID)\s+(\d{2})/(\d{4})Z\s+(\d+(?:\.\d+)?)([NS])\s+(\d+(?:\.\d+)?)([EW])",
        text,
    ):
        matches = [
            issued.replace(
                hour=int(hm[:2]), minute=int(hm[2:]), second=0, microsecond=0
            )
            + timedelta(days=n)
            for n in range(0, 8)
        ]
        valid = next((t for t in matches if t.day == int(day) and t >= issued), None)
        if not 0 <= float(lat) <= 90 or not 0 <= float(lon) <= 180:
            raise ValueError("Invalid NHC forecast coordinate")
        if valid:
            points.append(
                dict(
                    valid_at=valid.isoformat(),
                    latitude=float(lat) * (1 if ns == "N" else -1),
                    longitude=float(lon) * (1 if ew == "E" else -1),
                    kind="forecast",
                )
            )
    return points


def expand_event_index(html, item):
    """A few archive entries link to a second official event index."""
    children = []
    for link in body(html).select("a[href]"):
        parent = link.find_parent(["li", "p"])
        label = (parent or link).get_text(" ", strip=True)
        stamp = re.search(r"([A-Za-z]+\.?\s+\d{1,2},\s+20\d{2})", label)
        url = urljoin(BSEE, link["href"])
        if not stamp or not url.startswith(BSEE):
            continue
        try:
            published = (
                datetime.strptime(stamp[1].replace(".", ""), "%B %d, %Y")
                .date()
                .isoformat()
            )
        except ValueError:
            continue
        children.append(
            dict(
                item,
                source_url=url,
                archive_published_date=published,
                title=link.get_text(" ", strip=True),
            )
        )
    return children


def advisory_text(html, storm_id, product):
    """Mutable NHC text URLs must still match the feed's storm and advisory number."""
    soup = BeautifulSoup(html, "html.parser")
    text = (soup.find("pre") or soup).get_text(" ", strip=True)
    if not re.search(r"\b" + re.escape(storm_id) + r"\b", text, re.I):
        raise ValueError("NHC advisory storm identity mismatch")
    number = re.search(r"ADVISORY NUMBER\s+(\d+[A-Z]?)", text, re.I)
    expected = product.get("advNum")
    if expected and (
        not number or number[1].lstrip("0").upper() != str(expected).lstrip("0").upper()
    ):
        raise ValueError("NHC advisory number mismatch; feed/text publication race")
    issuance = datetime.fromisoformat(product["issuance"].replace("Z", "+00:00"))
    # Forecast advisories publish an unambiguous UTC date header.
    header = re.search(
        r"(\d{4}) UTC [A-Z]{3} ([A-Z]{3}) (\d{1,2}) (20\d{2})", text, re.I
    )
    if header:
        hm, month, day, year = header.groups()
        stamp = datetime.strptime(
            f"{year} {month} {day} {hm}", "%Y %b %d %H%M"
        ).replace(tzinfo=timezone.utc)
        if stamp != issuance:
            raise ValueError(
                "NHC advisory issuance mismatch; feed/text publication race"
            )
    return text


NEWS = BSEE + "newsroom/news-items"


def discover_news(html, url):
    """Discover dated shutdown releases from the official paginated newsroom."""
    soup = BeautifulSoup(html, "html.parser")
    main = soup.find("main")
    if main is None or not main.find("form", action="/newsroom/news-items"):
        raise ValueError("Unrecognized BSEE newsroom listing")
    reports = []
    for section in main.select(".bsee-section"):
        link, stamp = section.select_one("header h2 a[href]"), section.find("time")
        if not link or not stamp:
            continue
        title = link.get_text(" ", strip=True)
        if not re.search(
            r"(?:Monitors Gulf|Activity Statistics|Activity Final|Final Update)",
            title,
            re.I,
        ):
            continue
        name = re.search(
            r"(?:Hurricane|(?:Post-)?Tropical (?:Storm|Cyclone|Depression)|Invest)\s+([A-Za-z0-9-]+)",
            title,
            re.I,
        )
        if not name:
            continue
        published = datetime.strptime(
            stamp.get_text(" ", strip=True), "%B %d, %Y"
        ).date()
        source = urljoin(BSEE, link["href"])
        if source.startswith(BSEE):
            event_name = name[1].title()
            reports.append(
                dict(
                    source_url=source,
                    event_id=f"{published.year}-{event_name.lower()}",
                    event_name=event_name,
                    season=published.year,
                    related_events=[],
                    title=title,
                    archive_published_date=published.isoformat(),
                    discovery_basis="official_newsroom",
                )
            )
    next_link = main.select_one('a[aria-label="Next page"]')
    next_url = urljoin(url, next_link["href"]) if next_link else None
    if next_url and not next_url.startswith(NEWS + "?"):
        raise ValueError("Unexpected newsroom pagination URL")
    return reports, next_url
