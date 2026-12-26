"""Collect reviewed macro release editions into the shared vintage archive."""

import argparse
from datetime import date, datetime, timedelta, timezone
from functools import partial
import hashlib
import json
from pathlib import Path
from requests import HTTPError
import re
from urllib.parse import urljoin, urlsplit

from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.file_lock import locked
from backend.common.http import get, request as http_request
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture
from backend.common.source_hold import clear_hold, set_hold
from backend.markets.macro_market import calendar_sources as calendar
from backend.markets.macro_market import publisher_editions as parse
from backend.markets.macro_market import publisher_vintages as archive

BOARD = "https://www.federalreserve.gov/releases/"
BEA = "https://www.bea.gov/news/archive"
BEA_CURRENT = "https://www.bea.gov/news/current-releases"
BEA_NIPA = "https://apps.bea.gov"
BEA_NIPA_INDEX = (
    BEA_NIPA + "/histdata/core/data/Fea_DisplayChildrenC/"
    "?HistMainId=7&getFiles=false&getDirs=true"
)
BEA_NIPA_FILES = BEA_NIPA + "/HistData/Files/Releases/"
PHILLY = "https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/"
DOL = "https://www.dol.gov"
CLAIMS_ARCHIVE = "https://oui.doleta.gov/unemploy/archive.asp"
CENSUS = {
    "housing": "https://www.census.gov/construction/nrc/data/releases.html",
    "retail": "https://www.census.gov/retail/marts/historic_releases.html",
}
# Only these first-party statistical products have been reviewed for private
# retention and research. See docs/publisher-vintages.md for the terms and scope.
HOSTS = {
    "BLS": {"www.bls.gov"},
    "BEA": {"www.bea.gov", "apps.bea.gov"},
    "Board": {"www.federalreserve.gov"},
    "PhiladelphiaFed": {"www.philadelphiafed.org"},
    "Census": {"www.census.gov", "www2.census.gov"},
    "DOL": {"www.dol.gov", "oui.doleta.gov"},
}


def allowed(dataset, url):
    target = urlsplit(url)
    return (
        target.scheme == "https"
        and target.netloc in HOSTS[dataset.split("-")[0]]
        and not target.fragment
    )


def links(content, base, pattern):
    for anchor in calendar.html(content).select("a[href]"):
        url = urljoin(base, anchor["href"].strip())
        if re.fullmatch(pattern, urlsplit(url).path, re.I):
            yield url, anchor


def bls_links(fetch, slug):
    index = f"https://www.bls.gov/bls/news-release/{slug}.htm"
    content = fetch("BLS-" + slug, index)
    return sorted(set(calendar.bls_archive(content, slug)), reverse=True)


def bea_links(fetch, keyword, pages):
    urls = [
        BEA_CURRENT,
        *(f"{BEA}?title={keyword}&page={page}" for page in range(pages)),
    ]
    for url in urls:
        content = fetch("BEA-archive", url)
        found = []
        for href, anchor in links(content, url, r"/news/\d{4}/[^/]+/?"):
            title = calendar.words(anchor)
            if keyword == "Personal+Income+and+Outlays":
                target = title.startswith("Personal Income and Outlays,")
            else:
                target = re.match(
                    r"^(?:Gross Domestic Product, [1-4]|GDP [(])", title, re.I
                )
            if not target:
                continue
            row = anchor.find_parent("tr")
            if not row:
                continue
            stamp = re.search(parse.LONG_DATE, calendar.words(row))
            if stamp:
                found.append((parse.english_day(stamp[0]), href))
        yield from found


def bea_nipa_workbooks(content, section="Section2all_xls.xlsx"):
    """Map dated quarterly NIPA editions to their published section workbook."""
    payload = json.loads(content)
    found = {}
    for entry in payload["FileArray"]:
        path = entry.replace("\\", "/")
        match = re.fullmatch(
            r"/[^\s]+/HistData/Files/Releases/(GDP_and_PI/\d{4}/Q[1-4]/"
            r"(?:Advance|Second|Third|Initial|Updated)_([A-Za-z]+-\d{2}-\d{4}))",
            path,
            re.I,
        )
        if match:
            day = datetime.strptime(match[2], "%B-%d-%Y").date()
            url = BEA_NIPA_FILES + match[1] + "/" + section
            if day in found and found[day] != url:
                raise ValueError(f"Ambiguous BEA NIPA archive path for {day}")
            found[day] = url
    return found


def h10_links(fetch):
    index = BOARD + "h10/releaseDates.json"
    payload = json.loads(fetch("Board-H10", index))
    for year in payload:
        for month in year["Months"]:
            for day in month["Dates"]:
                stamp = datetime.strptime(day, "%Y%m%d").date()
                if stamp >= date(2019, 6, 24):
                    yield stamp, BOARD + f"h10/{day}/"


def g17_links(fetch):
    base = BOARD + "g17/"
    for url, _ in links(
        fetch("Board-G17", base + "default.htm"), base, r"/releases/g17/\d{8}/?"
    ):
        day = datetime.strptime(
            urlsplit(url).path.rstrip("/").split("/")[-1], "%Y%m%d"
        ).date()
        yield day, url


def claims_links(content, year):
    for url, _ in links(content, CLAIMS_ARCHIVE, rf"/press/{year}/\d{{6}}\.pdf"):
        day = datetime.strptime(urlsplit(url).path.split("/")[-1][:6], "%m%d%y").date()
        if day.year == year:
            yield day, url


def h15_historical():
    """Probe the Board's retired weekly release pages for the reviewed 2015–16 window."""
    day = date(2015, 1, 5)
    while day < date(2016, 10, 11):
        # Holiday weeks sometimes publish the weekly edition on Tuesday.
        for candidate in (day, day + timedelta(days=1)):
            yield candidate, BOARD + f"h15/{candidate:%Y%m%d}/"
        day += timedelta(days=7)


def sync(
    root=ROOT,
    request=get,
    *,
    form_request=http_request,
    backfill=False,
    recent_only=False,
    datasets=(),
):
    root = Path(root)
    report = root / "reports/publisher_vintages.json"
    errors, checked = {}, {}
    observations = 0

    def report_error(dataset, error, *, url=None):
        detail = dict(detail=str(error)[:250])
        if url is not None:
            detail["url"] = url
        if isinstance(error, HTTPError) and error.response is not None:
            detail["http_status"] = error.response.status_code
        errors.setdefault(dataset, []).append(detail)

    def fetch(dataset, url):
        if not allowed(dataset, url):
            raise ValueError(f"Unreviewed source URL: {url}")
        try:
            response = request(
                url, timeout=16, retries=1, provider="publisher_vintages"
            )
        except HTTPError as exc:
            if (
                dataset.startswith("BLS-")
                and exc.response is not None
                and exc.response.status_code == 403
            ):
                capture(
                    root,
                    "macro_vintages",
                    dataset + "-http-403",
                    exc.response.content,
                    url,
                )
            raise
        if not allowed(dataset, getattr(response, "url", None) or url):
            raise ValueError(f"Unreviewed publisher redirect: {url}")
        return response.content

    def saved_bytes(dataset, url):
        # Dataset receipts are scoped to a URL so an interrupted backfill
        # can reuse each verified byte capture without re-downloading it.
        base = root / "data/raw/macro_vintages/snapshots" / dataset
        for path in base.glob("*.json"):
            receipt = json.loads(path.read_text())
            if receipt["source_url"] == url:
                content = (root / receipt["raw_path"]).read_bytes()
                if hashlib.sha256(content).hexdigest() != receipt["raw_sha256"]:
                    raise ValueError(f"Publisher snapshot checksum mismatch: {url}")
                return content
        return None

    def include(dataset, url, parser, *, refresh=False, missing_ok=False):
        nonlocal observations
        try:
            retained = saved_bytes(dataset, url) if not refresh else None
            content = retained if retained is not None else fetch(dataset, url)
            parsed = parser(content)
            editions = parsed if isinstance(parsed, list) else [parsed]
            populated = [
                edition
                for edition in editions
                if edition.readings
                and (
                    edition.precision not in ("month", "quarter")
                    or edition.available_at <= datetime.now(timezone.utc)
                )
            ]
            if not populated:
                raise ValueError("No reviewed observations in the edition")
            observations += archive.retain(root, dataset, url, content, populated)
        except Exception as error:
            response = getattr(error, "response", None)
            if missing_ok and getattr(response, "status_code", None) == 404:
                return
            # HTTP errors and publisher workbook/PDF decoder failures are scoped to one edition.
            report_error(dataset, error, url=url)

    def run(dataset, collect):
        if datasets and dataset not in datasets:
            return
        try:
            collect()
            if dataset not in errors:
                checked[dataset] = utc_now()
        except Exception as error:
            report_error(dataset, error)

    def dated(dataset, entries, parser, limit):
        ordered = sorted(set(entries), reverse=True)[:limit]
        if not ordered:
            raise ValueError("No dated editions in the publisher archive")
        for day, url in ordered:
            include(dataset, url, partial(parser, expected=day))

    def bea(dataset, keyword):
        nonlocal observations
        entries = sorted(
            set(bea_links(fetch, keyword, 9 if backfill else 1)), reverse=True
        )
        if not entries:
            raise ValueError("No dated BEA news releases")
        nipa_workbooks = None
        for day, url in entries[: 160 if backfill else 8]:
            try:
                content = saved_bytes(dataset, url) or fetch(dataset, url)
                edition = parse.bea(content, day)
                if edition.readings:
                    observations += archive.retain(
                        root, dataset, url, content, [edition]
                    )
                receipt = capture(root, "macro_vintages", dataset, content, url)
                table = next(
                    (
                        link
                        for link, anchor in links(
                            content, url, r"/sites/default/files/[^/]+/[^/]+\.xlsx"
                        )
                        if "Tables Only" in calendar.words(anchor)
                    ),
                    None,
                )
                table_dataset = dataset + "-tables"
                parse_levels = parse.bea_tables
                if table is None and dataset in ("BEA-PCE", "BEA-GDP"):
                    section = (
                        "Section2all_xls.xlsx"
                        if dataset == "BEA-PCE"
                        else "Section1all_xls.xlsx"
                    )
                    if nipa_workbooks is None:
                        nipa_workbooks = bea_nipa_workbooks(
                            fetch("BEA-archive", BEA_NIPA_INDEX), section=section
                        )
                    if table := nipa_workbooks.get(day):
                        table_dataset = dataset + "-nipa"
                        parse_levels = (
                            parse.bea_nipa_pce
                            if dataset == "BEA-PCE"
                            else parse.bea_nipa_gdp
                        )
                if table is None:
                    raise ValueError("No edition-level BEA workbook for this release")
                workbook = saved_bytes(table_dataset, table) or fetch(
                    table_dataset, table
                )
                levels = parse_levels(workbook, edition)
                if not levels.readings:
                    raise ValueError("No reviewed BEA level columns")
                observations += archive.retain(
                    root,
                    table_dataset,
                    table,
                    workbook,
                    [levels],
                    publication_receipt=receipt,
                )
            except Exception as error:
                report_error(dataset, error, url=url)

    def workbook(code):
        nonlocal observations
        variable, basename, *_ = parse.RTDSM[code]
        base = PHILLY + variable.lower()
        dataset = "PhiladelphiaFed-" + variable
        content = fetch(dataset, base)
        pattern = rf"/-/media/.+/{basename}\.xlsx"
        url, _ = next(links(content, base, pattern))
        workbook_bytes = fetch(dataset, url)
        checksum = hashlib.sha256(workbook_bytes).hexdigest()
        now = datetime.now(timezone.utc)
        check = workbooks.get(dataset, {})
        if check.get("sha256") == checksum and (
            not check.get("next_at") or datetime.fromisoformat(check["next_at"]) > now
        ):
            return
        editions = parse.rtdsm(workbook_bytes, code)
        ready = [edition for edition in editions if edition.available_at <= now]
        if not ready:
            raise ValueError("No complete vintage windows in the workbook")
        observations += archive.retain(root, dataset, url, workbook_bytes, ready)
        next_at = min(
            (
                edition.available_at
                for edition in editions
                if edition.available_at > now
            ),
            default=None,
        )
        workbooks[dataset] = dict(
            sha256=checksum, next_at=next_at.isoformat() if next_at else None
        )

    def census(kind):
        index = CENSUS[kind]
        dataset = "Census-" + kind
        pattern = (
            r"/construction/nrc/pdf/newresconst_\d{6}\.pdf"
            if kind == "housing"
            else r"/retail/releases/historical/marts/adv\d{4}\.pdf"
        )
        urls = list(
            dict.fromkeys(
                url for url, _ in links(fetch(dataset, index), index, pattern)
            )
        )
        if not urls:
            raise ValueError("No dated Census PDFs in publisher archive")
        for url in urls[: 120 if backfill else 5]:
            token = url.rsplit(".", 1)[0].rsplit("/", 1)[-1][
                -6 if kind == "housing" else -4 :
            ]
            stamp = datetime.strptime(token, "%Y%m" if kind == "housing" else "%y%m")
            include(
                dataset,
                url,
                partial(parse.census, kind=kind, expected_period=str(stamp.date())),
            )

    def dol():
        dataset = "DOL-claims"
        include(dataset, DOL + "/ui/data.pdf", parse.claims, refresh=True)
        year = datetime.now(timezone.utc).year
        for archive_year in range(year, year - (6 if backfill else 1), -1):
            # The publisher's archive form uses POST for a read-only year filter.
            response = form_request(
                "POST",
                CLAIMS_ARCHIVE,
                data={"year": archive_year, "report": "press", "submit": "Submit"},
                timeout=16,
                retries=1,
                provider="publisher_vintages",
            )
            if not allowed(dataset, getattr(response, "url", None) or CLAIMS_ARCHIVE):
                raise ValueError("Unreviewed redirect from the DOL claims archive")
            dated(
                dataset,
                claims_links(response.content, archive_year),
                parse.claims,
                55 if backfill else 8,
            )

    with locked(root, "publisher_vintages"):
        previous = json.loads(report.read_text()) if report.exists() else {}
        workbooks = previous.get("workbooks", {})
        run(
            "Board-H15",
            lambda: include(
                "Board-H15",
                BOARD + "h15/",
                partial(parse.board_rates, release="h15"),
                refresh=True,
            ),
        )
        if backfill:

            def historical_h15():
                for day, url in h15_historical():
                    include(
                        "Board-H15",
                        url,
                        partial(parse.board_rates, release="h15", expected=day),
                        missing_ok=True,
                    )

            run("Board-H15", historical_h15)
        if not recent_only:
            for slug in ("cpi", "empsit"):
                dataset = "BLS-" + slug
                run(
                    dataset,
                    lambda: dated(
                        dataset,
                        bls_links(fetch, slug),
                        lambda content, expected: parse.bls(content, slug, expected),
                        120 if backfill else 8,
                    ),
                )
            for keyword in ("Gross+Domestic+Product", "Personal+Income+and+Outlays"):
                dataset = "BEA-" + ("GDP" if keyword.startswith("Gross") else "PCE")
                run(dataset, lambda: bea(dataset, keyword))
            run(
                "Board-H10",
                lambda: dated(
                    "Board-H10",
                    h10_links(fetch),
                    partial(parse.board_rates, release="h10"),
                    450 if backfill else 8,
                ),
            )
            run(
                "Board-G17",
                lambda: dated(
                    "Board-G17",
                    g17_links(fetch),
                    parse.industrial_production,
                    100 if backfill else 8,
                ),
            )
            for code, (variable, *_) in parse.RTDSM.items():
                run("PhiladelphiaFed-" + variable, lambda: workbook(code))
            for kind in CENSUS:
                run("Census-" + kind, lambda: census(kind))
            run("DOL-claims", dol)
        else:
            run(
                "DOL-claims",
                lambda: include(
                    "DOL-claims", DOL + "/ui/data.pdf", parse.claims, refresh=True
                ),
            )
        prior_errors = previous.get("errors", {})
        for dataset in checked:
            prior_errors.pop(dataset, None)
        merged_errors = {**prior_errors, **errors}
        access_restricted = sorted(
            name
            for name, items in merged_errors.items()
            if items
            and all(
                item.get("http_status") in (401, 403)
                # Reports from earlier revisions only stored Requests' error text.
                or (
                    "http_status" not in item
                    and re.match(r"40[13] Client Error:", item.get("detail", ""))
                )
                for item in items
            )
        )
        atomic_write_json(
            dict(
                computed_at=utc_now(),
                checked={**previous.get("checked", {}), **checked},
                components=archive.coverage(root),
                workbooks=workbooks,
                errors=merged_errors,
                access_restricted=access_restricted,
            ),
            report,
        )
        print(
            f"Publisher vintages: {observations:,} new rows, {len(errors)} datasets with gaps",
            flush=True,
        )
        # Publish independently of upstream failures: some editions may have committed.
        # Each output checks its own watermark so retries also repair interrupted publication.
        publication_failed = _publish(root)
        if not datasets and not recent_only:
            if (
                not publication_failed
                and merged_errors
                and set(access_restricted) == set(merged_errors)
            ):
                now = datetime.now(timezone.utc)
                set_hold(
                    root,
                    "publisher_vintages",
                    now + timedelta(hours=24),
                    kind="access_restricted",
                    now=now,
                    reason=(
                        "Publisher access denied on "
                        + ", ".join(access_restricted)
                        + "; retained editions preserved"
                    ),
                )
            else:
                clear_hold(root, "publisher_vintages")
    return int(bool(errors) or publication_failed)


def _publish(root):
    from backend.markets.energy.sync import publish_macro_vintages
    from backend.markets.macro_market.sync_calendar import refresh_vintages

    def publish_catalog(root):
        if cutoff := archive.watermark(root):
            publish_macro_vintages(root, cutoff)

    failed = False
    for name, refresh in (("catalog", publish_catalog), ("calendar", refresh_vintages)):
        try:
            refresh(root)
        except Exception as error:
            print(
                f"Macro {name} publication failed: {redact_sensitive_text(error)}",
                flush=True,
            )
            failed = True
    return failed


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=ROOT)
    choices = (
        "BLS-cpi",
        "BLS-empsit",
        "BEA-GDP",
        "BEA-PCE",
        "Board-H10",
        "Board-H15",
        "Board-G17",
        "Census-housing",
        "Census-retail",
        "DOL-claims",
        *("PhiladelphiaFed-" + spec[0] for spec in parse.RTDSM.values()),
    )
    cli.add_argument(
        "--dataset", dest="datasets", action="append", choices=choices, default=[]
    )
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument("--backfill", action="store_true")
    modes.add_argument("--recent-only", action="store_true")
    return sync(**vars(cli.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
