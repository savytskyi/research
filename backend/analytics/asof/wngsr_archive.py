"""Recover dated WNGSR evidence from EIA reports and companion editions."""

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import time

from bs4 import BeautifulSoup
from requests import Session

from backend.common.common import ROOT, utc_now
from backend.common.file_lock import locked
from backend.common.http import get
from backend.common.snapshots import capture
from backend.common.publisher_calendar import wngsr_override_reference
from backend.markets.energy.db import Database
from backend.markets.energy.models import Series, digest
from backend.markets.energy.store import SERIES_COLUMNS
from backend.storage.ingest import upsert
from backend.markets.energy.vintage_store import _insert_vintages

WEEKLY = "https://www.eia.gov/naturalgas/weekly/"
INDEX = WEEKLY + "includes/archive.php"
SUPPLEMENT = WEEKLY + "supplement/"
REPORT = "https://ir.eia.gov/ngs/ngs.html"
REVISIONS = "https://ir.eia.gov/ngs/revisions.xls"
SOURCE = "EIA/WNGSR/"
QUALITY = "publisher_edition_date"
NATIONAL = "lower48"
REGIONS = {
    "total": NATIONAL,
    "total lower 48": NATIONAL,
    "east": "east",
    "midwest": "midwest",
    "mountain": "mountain",
    "pacific": "pacific",
    "south central": "south_central",
    "salt": "salt",
    "nonsalt": "nonsalt",
    "non-salt": "nonsalt",
    "west": "legacy_west",
    "producing": "legacy_producing",
}
# East changed boundaries when EIA introduced the five-region report.
FIVE_REGIONS_START = "2015-11-13"
DAY = r"[A-Z][a-z]+ \d{1,2}, \d{4}"
NUMBER = r"[+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)"
BILLION = r"(?:Bcf|billion cubic feet\s*\(Bcf\))"
UPDATE_ISSUE = re.compile(
    r'href="(/naturalgas/weekly/archivenew_ngwu/(\d{4})/(\d\d)_(\d\d))/?\s*"'
)


def update_issues(content):
    result = {
        f"{year}-{month}-{day}": "https://www.eia.gov" + path + "/"
        for path, year, month, day in UPDATE_ISSUE.findall(content)
        if year >= "2002"
    }
    result["2026-01-22"] = WEEKLY  # Final edition, retained at the landing page.
    return result


def long_date(text):
    return datetime.strptime(text, "%B %d, %Y").date()


def table_date(text):
    if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
        return date.fromisoformat(text)
    return datetime.strptime(text, "%m/%d/%y").date()


def text(tag):
    return " ".join(tag.get_text(" ", strip=True).split())


def number(raw):
    return int(raw.replace(",", "").replace("−", "-"))


def observation(columns, region, raw):
    match = re.fullmatch(rf"({NUMBER})(?:\s*R)?", raw)
    if not match:
        return None
    original = match[1]
    value = number(original)
    if columns in ("level", "prior", "average") and value < 0:
        return None
    return region, columns, original, value


def storage_table(table, period, *, report):
    if not table:
        return None
    rows = [
        [
            text(cell)
            for cell in row.find_all(["th", "td"], recursive=False)
            if not report
            or not {"flag", "no-border"}.intersection(cell.get("class", []))
        ]
        for row in table.find_all("tr")
    ]
    if not any("billion cubic feet" in cell.lower() for row in rows for cell in row):
        return None
    header = next((row for row in rows if row and row[0] == "Region"), [])
    try:
        if (
            len(header) < 4
            or table_date(header[1]) != period
            or table_date(header[2]) != period - timedelta(days=7)
            or header[3].lower() not in ("change", "net change")
        ):
            return None
    except ValueError:
        return None
    values = {}
    for row in rows:
        if len(row) < 4 or (region := REGIONS.get(row[0].lower())) is None:
            continue
        if region == "east" and str(period) < FIVE_REGIONS_START:
            region = "legacy_east"
        columns = [(1, "level"), (2, "prior"), (3, "change")]
        if report and len(row) == 9 and header[4:5] == ["implied flow"]:
            columns += [(4, "flow"), (7, "average")]
        for index, field in columns:
            if (
                field == "prior"
                and str(period) == FIVE_REGIONS_START
                and region != NATIONAL
            ):
                continue
            if value := observation(field, region, row[index]):
                key = (region, field)
                if key in values and values[key] != value:
                    raise ValueError(
                        f"Conflicting storage table row for {region}/{field}"
                    )
                values[key] = value
    return values


def storage_period(published, root=ROOT):
    # Companion archives can embed a newer rolling table. Require its reference
    # to match the publisher's calendar; the dated report carries its own week.
    return wngsr_override_reference(published, root) or (
        published - timedelta(days=(published.weekday() - 4) % 7 or 7)
    )


def prose_values(parts, period, *, legacy=False):
    date_text = rf"{period:%B} 0?{period.day}(?!\d)"
    content = " ".join(text(p) for p in parts)
    change = re.search(
        rf"\bnet (injections|withdrawals)(?: (?:into|from|to) (?:storage|working gas))?"
        rf" (?:totaled|were|of) ({NUMBER}) {BILLION} "
        rf"(?:for the week ending|as of Friday,) {date_text}",
        content,
        re.I,
    )
    level_pattern = (
        rf"\bworking (?:natural )?gas (?:stocks|(?:in (?:underground )?storage)) "
        rf"(?:totaled|were|was|increased to|decreased to|declined to|remained at|reach(?:ed)? a record)"
        rf" ({NUMBER}) {BILLION}"
    )
    level = re.search(level_pattern, content, re.I)
    level_dated = re.search(
        level_pattern + rf" as of Friday, {date_text}(?:, (\d{{4}}))?", content, re.I
    )
    if level_dated and level_dated[2] and int(level_dated[2]) != period.year:
        raise ValueError("Storage level observation date does not match")
    followup = (
        re.match(
            rf",?\s*according to EIA estimates\. This amount represents a net "
            rf"(injection|withdrawal) of ({NUMBER}) Bcf from the previous week",
            content[level_dated.end() :],
            re.I,
        )
        if level_dated and not change
        else None
    )
    change = change or followup
    if legacy and level and not change:
        change = re.search(
            rf"\bworking (?:natural )?gas (?:stocks )?"
            rf"(climbed|rose|increased|fell|declined|decreased) by ({NUMBER}) {BILLION} "
            rf"for the week ending {date_text}",
            content,
            re.I,
        )
    if not level or not (change or level_dated):
        return {}
    values = {"level": observation("level", NATIONAL, level[1])}
    if change:
        raw = change[2]
        signed = (
            "-" + raw
            if change[1].lower()
            in ("withdrawal", "withdrawals", "fell", "declined", "decreased")
            and number(raw)
            else raw
        )
        values["change"] = observation("change", NATIONAL, signed)
    if legacy and level_dated:
        # Legacy articles explicitly distinguish implied flow from stock change.
        flow = re.search(
            rf"\bimplied (?:net )?(injection|withdrawal) (?:was|of) ({NUMBER}) Bcf",
            content[level_dated.end() : level_dated.end() + 420],
            re.I,
        )
        if flow:
            raw = (
                "-" + flow[2]
                if flow[1].lower() == "withdrawal" and number(flow[2])
                else flow[2]
            )
            values["flow"] = observation("flow", NATIONAL, raw)
    # Keep the publisher's stated comparison, including the sign it gives in prose.
    comparison = re.match(
        rf", which is ({NUMBER}) Bcf (?:\(\d+%\) )?(more|less|higher|lower) than the five-year average",
        content[level.end() :],
        re.I,
    )
    if not comparison and level_dated and not legacy:
        comparison = re.match(
            rf" as of Friday, {date_text}(?:, \d{{4}})?, according to EIA estimates\. Stocks were "
            rf"({NUMBER}) Bcf (?:\(\d+%\) )?(more|less|higher|lower) than the five-year average",
            content[level.end() :],
            re.I,
        )
    if not comparison and followup:
        comparison = re.search(
            rf" and ({NUMBER}) Bcf (above|below) the five-year average of",
            content[level_dated.end() : level_dated.end() + 300],
            re.I,
        )
    if comparison:
        raw = comparison[1]
        if comparison[2].lower() in ("below", "less", "lower") and number(raw):
            raw = "-" + raw
        values["deviation"] = observation("deviation", NATIONAL, raw)
    return {(NATIONAL, field): value for field, value in values.items() if value}


def update_edition(content, day, *, root=ROOT):
    soup = BeautifulSoup(content, "html.parser")
    header = re.search(rf"Release date:\s*({DAY})", text(soup), re.I)
    if not header or str(long_date(header[1])) != day:
        raise ValueError("Weekly Update release date does not match archive index")
    reference = storage_period(date.fromisoformat(day), root)
    panel = soup.find(id="tabs-storage-2")
    table = panel.find("table") if panel else None
    values = storage_table(table, reference, report=False)
    anchor = soup.find(id="jm-storage") or soup.find(attrs={"name": "jm-storage"})
    prose = {}
    if anchor and (heading := anchor.find_parent(["h2", "h3", "h4", "strong"])):
        parts = []
        for sibling in heading.next_siblings:
            if sibling.name in ("h2", "h3", "h4", "table") or len(parts) == 4:
                break
            if sibling.name in ("p", "ul"):
                parts.append(sibling)
        prose = prose_values(parts, reference, legacy=True)
    if not prose and day < "2011-01-01":
        # Old Word-generated pages have no uniform storage anchor. Require the
        # exact dated, EIA-attributed storage sentence before considering prose.
        attribution = re.search(
            rf"working (?:natural )?gas in (?:underground )?storage .{{1,75}}"
            rf"as of Friday, {reference:%B} 0?{reference.day}(?!\d).{{0,150}}"
            r"Weekly Natural Gas Storage Report",
            text(soup),
            re.I,
        )
        if attribution:
            block = text(soup)[attribution.start() : attribution.end() + 450]
            prose = prose_values(
                [BeautifulSoup(block, "html.parser")], reference, legacy=True
            )
    if values and (NATIONAL, "level") in values and (NATIONAL, "change") in values:
        if any(
            key in values and values[key][3] != value[3] for key, value in prose.items()
        ):
            raise ValueError("Weekly Update storage prose conflicts with its table")
        values.update({key: value for key, value in prose.items() if key not in values})
        return str(reference), list(values.values())
    if prose:
        return str(reference), list(prose.values())
    raise ValueError("No matching dated storage table or unambiguous Lower 48 prose")


def supplement_edition(content, day, date_evidence, *, root=ROOT):
    if str(long_date(date_evidence["release-date"])) != day:
        raise ValueError("Supplement date does not match its dated edition")
    period = storage_period(date.fromisoformat(day), root)
    parts = BeautifulSoup(content, "html.parser").find_all("li")
    values = prose_values(parts, period)
    if (NATIONAL, "level") not in values or (NATIONAL, "change") not in values:
        raise ValueError("No unambiguous Lower 48 values for the Supplement week")
    date_text = rf"as of Friday, {period:%B} 0?{period.day}(?!\d)"
    if not re.search(
        rf"stocks totaled {NUMBER} {BILLION} {date_text}|gas in storage totaled {NUMBER} {BILLION} {date_text}",
        " ".join(map(text, parts)),
        re.I,
    ):
        raise ValueError("Supplement stock observation date does not match")
    return str(period), list(values.values())


def report_edition(content, *, root=ROOT):
    soup = BeautifulSoup(content, "html.parser")
    header = re.search(
        rf"for week ending\s+({DAY})\s*\|\s*Released:\s*({DAY})", text(soup)
    )
    if not header:
        raise ValueError("WNGSR release header unavailable")
    period, released = map(long_date, header.groups())
    override = wngsr_override_reference(released, root)
    if (
        period.weekday() != 4
        or not 1 <= (released - period).days <= 14
        or (override is not None and period != override)
    ):
        raise ValueError("WNGSR reference date does not match release week")
    values = storage_table(soup.select_one("table.simpletablengs"), period, report=True)
    if (
        not values
        or (NATIONAL, "change") not in values
        or (NATIONAL, "level") not in values
    ):
        raise ValueError("WNGSR dated stock table unavailable")
    return str(released), str(period), list(values.values())


def series_definition(region, field):
    field = "level" if field == "prior" else field
    metric = {
        "change": "stock_change",
        "flow": "stock_change",
        "deviation": "stock_adjustment",
    }.get(field, "stocks")
    return Series(
        "EIA",
        f"wngsr/{region}/{field}",
        "US",
        "gas",
        "natural_gas",
        metric,
        "weekly",
        "bcf",
        f"WNGSR {region} {field}",
        scope=region,
    )


def vintage_rows(day, period, values, evidence, kind):
    for region, field, original, value in values:
        ref = (
            str(date.fromisoformat(period) - timedelta(days=7))
            if field == "prior"
            else period
        )
        source = f"{SOURCE}{kind}/{region}/{field}"
        sha = evidence["raw_sha256"]
        # Archive-only series keys are scoped to this adapter. Net change and implied
        # flow retain separate identities, as do the old and new EIA regions.
        sid = series_definition(region, field).id
        yield (
            sid,
            ref,
            value,
            original,
            "bcf",
            day,
            day,
            QUALITY,
            source,
            evidence["first_seen_at"],
            evidence["raw_path"],
            sha,
            digest([sid, ref, original, day, source, sha]),
            day,
        )


def editions(root, *, first=None, last=None):
    """Read date-verified evidence with lineage. Previous-week comparators remain dated."""
    db = Database(root)
    if not db.exists():
        return []
    return db.execute(
        """SELECT id, series_id, period, publication_date, availability_date, availability_quality,
                  source_dataset, original_value, value, unit, retrieved_at,
                  raw_path, raw_sha256, content_hash,
                  split_part(source_dataset, '/', 3) AS edition,
                  split_part(source_dataset, '/', 4) AS region,
                  split_part(source_dataset, '/', 5) AS field
        FROM historical_vintages
        WHERE starts_with(source_dataset, ?) AND availability_quality=? AND unit='bcf' AND period < publication_date
          AND publication_date BETWEEN ? AND ?
        ORDER BY publication_date, period, id""",
        [SOURCE, QUALITY, first or "0001-01-01", last or "9999-12-31"],
    ).fetchall()


def national_releases(root):
    evidence = originals(editions(root))
    result = {}
    for (period, region, field), row in evidence.items():
        if region == NATIONAL:
            result.setdefault(period, {})[field] = row
    return result


def through(releases, end):
    """Each WNGSR field can come from a different dated companion."""
    return {
        period: eligible
        for period, fields in releases.items()
        if period <= end
        and (
            eligible := {
                key: row
                for key, row in fields.items()
                if row["publication_date"] <= end
            }
        )
    }


def seasonal_observation(fields, *, by=None):
    """Select the original dated seasonal comparison available by the anchor date."""
    candidates = []
    if deviation := fields.get("deviation"):
        candidates.append(
            dict(
                value=deviation["value"], publication_date=deviation["publication_date"]
            )
        )
    level, average = fields.get("level"), fields.get("average")
    if level and average and level["publication_date"] == average["publication_date"]:
        candidates.append(
            dict(
                value=level["value"] - average["value"],
                publication_date=level["publication_date"],
            )
        )
    return min(
        (row for row in candidates if by is None or row["publication_date"] <= by),
        key=lambda row: row["publication_date"],
        default=None,
    )


def seasonal(fields):
    observation = seasonal_observation(fields)
    return observation["value"] if observation else None


def changed_comparators(rows):
    """Later dated prior-week stocks which differ from independently evidenced originals."""
    original = originals(rows)
    revised = {}
    for row in rows:
        key = (row["period"], row["region"], "level")
        first = original.get(key)
        if (
            row["field"] == "prior"
            and first
            and first["publication_date"] < row["publication_date"]
            and first["value"] != row["value"]
        ):
            revised[row["period"], row["region"], row["publication_date"]] = dict(row)
    return list(revised.values())


def originals(rows):
    """Prefer the report; reject conflicting values within one evidence tier."""
    by_key = defaultdict(list)
    for row in rows:
        if row["field"] != "prior":
            by_key[row["period"], row["region"], row["field"]].append(dict(row))
    result = {}
    for key, candidates in by_key.items():
        first = min(row["publication_date"] for row in candidates)
        dated = [row for row in candidates if row["publication_date"] == first]
        direct = [row for row in dated if row["edition"] == "report"]
        best = direct or dated
        if len({row["value"] for row in best}) == 1:
            result[key] = min(
                best,
                key=lambda row: json.dumps(
                    {k: v for k, v in row.items() if k != "id"},
                    sort_keys=True,
                    default=str,
                ),
            )
    return result


def _receipt(root, dataset, content, url, stamp):
    path = capture(root, "eia", dataset, content, url, retrieved_at=stamp)
    return json.loads((root / path).read_text())


def sync(root, start, end, *, apply=False, current=False, retained_dir=None):
    """Use a bounded backfill or capture the rolling official report going forward."""
    gaps, staged, counts = [], [], defaultdict(int)
    definitions = {}
    root = Path(root)
    with locked(root, "wngsr_archive"), Session() as session:

        def fetch(url):
            response = get(url, timeout=20, retries=1, session=session)
            return response.content, utc_now()

        def retain(dataset, payload, url, stamp):
            if apply:
                return _receipt(root, dataset, payload, url, stamp)
            return None

        def add(kind, day, period, values, payload, url, stamp):
            counts[kind] += 1
            if receipt := retain(f"wngsr_{kind}_{day}", payload, url, stamp):
                for region, field, _, _ in values:
                    definition = series_definition(region, field)
                    definitions[definition.id] = definition
                staged.extend(vintage_rows(day, period, values, receipt, kind))
            if len(staged) >= 500:
                flush()

        def flush():
            if staged:
                db = Database(root)
                if definitions:
                    rows = []
                    for definition in definitions.values():
                        item = definition.definition()
                        rows.append(
                            {
                                **{key: item[key] for key in SERIES_COLUMNS},
                                "definition": json.dumps(item),
                            }
                        )
                    with db.write(priority="bulk") as connection:
                        upsert(connection.con, "series", rows, keys=["id"])
                    definitions.clear()
                counts["inserted"] += _insert_vintages(db, staged)
                staged.clear()

        if current:
            payload, stamp = fetch(REPORT)
            try:
                day, period, values = report_edition(payload, root=root)
            except ValueError:
                retain("wngsr_report_unparsed", payload, REPORT, stamp)
                raise
            add("report", day, period, values, payload, REPORT, stamp)
            flush()
            return dict(counts=counts, gaps=gaps)

        index, stamp = fetch(INDEX)
        retain("wngsr_weekly_update_index", index, INDEX, stamp)
        for day, url in sorted(update_issues(index.decode("utf-8")).items()):
            if not start <= day <= end:
                continue
            try:
                local = retained_dir / f"{day}.html" if retained_dir else None
                if local is not None and local.is_file():
                    stamp = local.with_suffix(".utc").read_text().strip()
                    if datetime.fromisoformat(stamp).utcoffset() is None:
                        raise ValueError(
                            "Retained retrieval timestamp must specify a timezone"
                        )
                    payload = local.read_bytes()
                else:
                    time.sleep(0.35)
                    payload, stamp = fetch(url)
                period, values = update_edition(payload, day, root=root)
                add("weekly_update", day, period, values, payload, url, stamp)
            except (ValueError, OSError) as exc:
                gaps.append(dict(date=day, edition="weekly_update", reason=str(exc)))

        url = SUPPLEMENT + "content/release_dates.json"
        index, stamp = fetch(url)
        retain("wngsr_supplement_index", index, url, stamp)
        for item in json.loads(index)["past-publications"]:
            day = date.fromisoformat(item["release-date"]).isoformat()
            if not start <= day <= end:
                continue
            base = SUPPLEMENT + f"archive/{day.replace('-', '/')}/content/"
            dates_url = base + "release_dates.json"
            url = base + "bullets_storage_1.html"
            try:
                dates, dates_stamp = fetch(dates_url)
                payload, stamp = fetch(url)
                period, values = supplement_edition(
                    payload, day, json.loads(dates), root=root
                )
                retain("wngsr_supplement_date_" + day, dates, dates_url, dates_stamp)
                add("supplement", day, period, values, payload, url, stamp)
            except (ValueError, KeyError, OSError) as exc:
                gaps.append(dict(date=day, edition="supplement", reason=str(exc)))

        flush()
        try:
            payload, stamp = fetch(REVISIONS)
            retain("wngsr_revision_workbook", payload, REVISIONS, stamp)
        except (ValueError, OSError) as exc:
            gaps.append(dict(edition="revision_workbook", reason=str(exc)))
    return dict(counts=counts, gaps=gaps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--current", action="store_true", help="Capture the rolling WNGSR table"
    )
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--retained-dir",
        type=Path,
        help="Reuse dated EIA Update HTML and its UTC retrieval sidecar",
    )
    args = parser.parse_args()
    if not args.current and (not args.start or args.start > args.end):
        parser.error("Provide a valid --start/--end range or select --current")
    print(
        json.dumps(
            sync(
                ROOT,
                str(args.start),
                str(args.end),
                apply=args.apply,
                current=args.current,
                retained_dir=args.retained_dir,
            )
        )
    )


if __name__ == "__main__":
    main()
