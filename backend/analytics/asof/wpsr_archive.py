"""Original stocks, petroleum flows and utilization from dated EIA WPSR editions.

EIA's robots.txt disallows automated access to the edition archive (/*archive/), so this module makes no
requests. Download an edition's files in a browser and import them. Retained editions can be reprocessed offline.
"""

import argparse
import csv
from contextlib import nullcontext
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re

from bs4 import BeautifulSoup

from backend.common.common import ROOT
from backend.common.file_lock import locked
from backend.common.snapshots import capture
from backend.markets.energy.db import Database
from backend.markets.energy.models import digest
from backend.markets.energy.vintage_store import _insert_vintages

BASE = "https://www.eia.gov/petroleum/supply/weekly/archive/"
SOURCE = "EIA/WPSR/table1"
QUALITY = "publisher_edition_date"
SERIES = "WCESTUS1"
STOCKS = {
    SERIES: "Commercial (Excluding SPR)",
    "WCSSTUS1": "Strategic Petroleum Reserve (SPR)",
    "WCRSTUS1": "Crude Oil",
    "WGTSTUS1": "Total Motor Gasoline",
    "WDISTUS1": "Distillate Fuel Oil",
    "WKJSTUS1": "Kerosene-Type Jet Fuel",
    "WTTSTUS1": "Total Stocks (Including SPR)",
}
FLOWS = {
    "WCRFPUS2": ("Crude Oil Supply", "Domestic Production"),
    "WCRIMUS2": ("Crude Oil Supply", "Imports"),
    "WCREXUS2": ("Crude Oil Supply", "Exports"),
    "WCRRIUS2": ("Crude Oil Supply", "Crude Oil Input to Refineries"),
    "WRPUPUS2": ("Products Supplied", "Total"),
}
TABLE9 = {
    "W_EPC0_SAX_YCUOK_MBBL": ("Stocks (Million Barrels)", "Cushing, Oklahoma"),
    "WPULEUS3": ("Refiner Inputs and Utilization", "Percent Utilization"),
}
SERIES_UNITS = {
    **dict.fromkeys(STOCKS, "kb"),
    **dict.fromkeys(FLOWS, "kb/d"),
    "W_EPC0_SAX_YCUOK_MBBL": "kb",
    "WPULEUS3": "%",
}
SOURCES = (SOURCE, "EIA/WPSR/table9", "EIA/WPSR/psw02.2")
NATIVE_UNITS = {
    "kb": "thousand barrels",
    "kb/d": "thousand barrels per day",
    "%": "percent",
}
LEGACY_CSV_DIRECTORY_LAST = "2026-10-15"
# Files imported for one edition, in the order they are read. A later table never replaces a value already read.
TABLES = {
    "psw02.2": frozenset(SERIES_UNITS),
    "table1": STOCKS.keys() | FLOWS.keys(),
    "table9": TABLE9.keys(),
}


def edition_url(day, name):
    """EIA's address of an edition file, kept as the source of manually downloaded copies."""
    dated = day.replace("-", "_")
    base = f"{BASE}{day[:4]}/{dated}/"
    if name == "issue":
        return f"{base}wpsr_{dated}.php"
    folder = "csv" if day <= LEGACY_CSV_DIRECTORY_LAST else "download"
    return f"{base}{folder}/{name}.csv"


def _issue_matches(content, period, published):
    text = BeautifulSoup(content, "html.parser").get_text(" ", strip=True)
    match = re.search(
        r"Data for week ending\s+([A-Za-z]+ \d{1,2}, \d{4})[\s|]*"
        r"Release Date:\s*([A-Za-z]+ \d{1,2}, \d{4})",
        text,
    )
    if not match:
        return False
    return tuple(
        datetime.strptime(text_date, "%B %d, %Y").date().isoformat()
        for text_date in match.groups()
    ) == (period, published)


def _csv_rows(content):
    try:
        table = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Legacy EIA footnotes include Windows punctuation after the stock table.
        table = content.decode("cp1252")
    return list(csv.reader(table.splitlines()))


def _stock_rows(content, published):
    rows = _csv_rows(content)
    if not rows or rows[0][:1] != ["STUB_1"]:
        raise ValueError("Unexpected WPSR table header")
    reference = rows[0][1].strip()
    fmt = "%m/%d/%Y" if len(reference.rsplit("/", 1)[-1]) == 4 else "%m/%d/%y"
    period = datetime.strptime(reference, fmt).date()
    if (
        period.weekday() != 4
        or not 1 <= (date.fromisoformat(published) - period).days <= 14
    ):
        raise ValueError("WPSR issue and observation dates do not align")
    # Table 1 also carries a separate supply and disposition section.
    labels = {}
    for row in rows[1:]:
        if row and row[0] == "STUB_1":
            break
        if len(row) >= 2:
            labels.setdefault(row[0].strip(), []).append(row[1].replace(",", ""))
    return str(period), labels


def _stock_value(labels, code):
    matches = labels.get(STOCKS[code], [])
    if len(matches) != 1 or not re.fullmatch(r"[0-9]+(?:\.\d{1,3})?", matches[0]):
        raise ValueError(f"WPSR stock level missing or ambiguous for {code}")
    original = matches[0]
    value = Decimal(original)
    if not 0 < value <= 3000 or (code == SERIES and not 100 <= value <= 1000):
        raise ValueError(f"WPSR stock level outside expected scale for {code}")
    return original, float(value * 1000)


def stock_level(content, published):
    """Read the commercial crude row by itself."""
    period, labels = _stock_rows(content, published)
    return period, *_stock_value(labels, SERIES)


def _value(raw, code, *, scale=1):
    raw = raw.strip().replace(",", "")
    if not re.fullmatch(r"[0-9]+(?:\.\d+)?", raw):
        raise ValueError(f"WPSR value missing for {code}")
    value = float(Decimal(raw) * scale)
    if SERIES_UNITS[code] == "%" and not 0 <= value <= 110:
        raise ValueError(f"WPSR utilization outside expected scale for {code}")
    return raw, value


def _legacy_values(content, published, table):
    rows = _csv_rows(content)
    if table == "table1":
        period, labels = _stock_rows(content, published)
        _stock_value(labels, SERIES)
        values = {
            code: _stock_value(labels, code)
            for code in STOCKS
            if len(labels.get(STOCKS[code], [])) == 1
            and re.fullmatch(r"[0-9]+(?:\.\d{1,3})?", labels[STOCKS[code]][0])
        }
        start = next(
            (i for i, row in enumerate(rows) if row[:2] == ["STUB_1", "STUB_2"]), None
        )
        if start is None:
            return period, values
        rows = rows[start:]
        codes = FLOWS
    else:
        values, codes = {}, TABLE9
    if not rows or rows[0][:2] != ["STUB_1", "STUB_2"]:
        raise ValueError(f"Unexpected WPSR {table} header")
    reference = rows[0][2].strip()
    fmt = "%m/%d/%Y" if len(reference.rsplit("/", 1)[-1]) == 4 else "%m/%d/%y"
    second_period = _validated_period(
        datetime.strptime(reference, fmt).date(), published
    )
    if table == "table1" and second_period != period:
        raise ValueError("WPSR sections disagree on week ending")
    for code, labels in codes.items():
        matches = [
            row[2]
            for row in rows[1:]
            if len(row) >= 3
            and (row[0].strip(), re.sub(r"^\(\d+\)\s*", "", row[1].strip())) == labels
        ]
        if len(matches) == 1:
            raw = matches[0]
            if re.fullmatch(r"[0-9][0-9,.]*", raw.strip()):
                values[code] = _value(
                    raw,
                    code,
                    scale=1000 if code in TABLE9 and SERIES_UNITS[code] == "kb" else 1,
                )
    return second_period, values


def _validated_period(period, published):
    if (
        period.weekday() != 4
        or not 1 <= (date.fromisoformat(published) - period).days <= 14
    ):
        raise ValueError("WPSR issue and observation dates do not align")
    return period.isoformat()


def parse_edition(content, published, table):
    if table != "psw02.2":
        return _legacy_values(content, published, table)
    rows = _csv_rows(content)
    reader = (dict(zip(rows[0], row, strict=True)) for row in rows[1:] if row)
    values, periods = {}, set()
    for row in reader:
        code = row["Sourcekey"]
        if code not in SERIES_UNITS or row["Frequency"] != "Weekly":
            continue
        if (
            row["Release_Date"] != published
            or row["Units"] != NATIVE_UNITS[SERIES_UNITS[code]]
        ):
            raise ValueError(f"Unexpected WPSR release or units for {code}")
        periods.add(_validated_period(date.fromisoformat(row["Date"]), published))
        if row["Suppression_Flag"]:
            continue
        candidate = _value(row["Value"], code)
        if code in values and values[code] != candidate:
            raise ValueError(f"Conflicting WPSR observations for {code}")
        values[code] = candidate
    if len(periods) != 1 or SERIES not in values:
        raise ValueError("Missing or inconsistent dated WPSR data")
    return periods.pop(), values


def levels(db, code=SERIES, *, lineage=False):
    """Observation period, original publication date and study units, with optional edition evidence."""
    return _level_rows(db, [code], lineage=lineage, include_code=False)


def _level_rows(db, codes, *, lineage=False, include_code=True):
    evidence = (
        ", v.id, v.series_id, s.source_series_id, v.source_dataset, v.availability_quality,"
        " v.original_value, v.unit, v.retrieved_at, v.raw_path, v.raw_sha256, v.content_hash"
        if lineage
        else ""
    )
    prefix = "s.source_series_id, " if include_code else ""
    return db.execute(
        f"""SELECT {prefix}v.period, v.publication_date,
            v.value / CASE WHEN s.source_series_id IN (SELECT unnest(?)) THEN 1000 ELSE 1 END AS value{evidence}
        FROM historical_vintages v JOIN series s ON v.series_id=s.id
        WHERE v.source_dataset IN (SELECT unnest(?))
          AND v.availability_quality=? AND s.source_series_id IN (SELECT unnest(?))
          AND s.source='EIA' AND s.frequency='weekly' AND v.unit=s.unit
          AND s.unit=map_extract_value(map(?, ?), s.source_series_id)
          AND v.period < v.publication_date
        WINDOW issue AS (PARTITION BY s.source_series_id, v.period, v.publication_date)
        QUALIFY row_number() OVER (
            PARTITION BY s.source_series_id, v.period ORDER BY v.publication_date, v.content_hash, v.id
        ) = 1
        AND count(v.value) OVER issue = count(*) OVER issue
        AND min(v.value) OVER issue = max(v.value) OVER issue
        AND isfinite(v.value)
        ORDER BY v.period""",
        [
            [code for code in codes if SERIES_UNITS[code] == "kb"],
            list(SOURCES),
            QUALITY,
            codes,
            list(SERIES_UNITS),
            list(SERIES_UNITS.values()),
        ],
    ).fetchall()


def levels_by_code(db, codes):
    """Read original editions for several series in a single scan."""
    result = {code: [] for code in codes}
    for code, period, published, value in _level_rows(db, codes):
        result[code].append((period, published, value))
    return result


def _local_edition(root, dataset, url):
    base = root / "data/raw/eia/snapshots"
    receipts = list((base / dataset).glob("*.json"))
    if not receipts:
        return None
    if len(receipts) != 1:
        raise ValueError(f"Multiple local receipts for {dataset}")
    receipt = json.loads(receipts[0].read_text())
    sha = receipts[0].stem
    path = base / (sha + ".bin")
    content = path.read_bytes()
    if (
        hashlib.sha256(content).hexdigest() != sha
        or receipt["raw_sha256"] != sha
        or receipt["source_url"] != url
        or receipt["raw_path"] != str(path.relative_to(root))
    ):
        raise ValueError(f"Invalid local evidence for {dataset}")
    return content, receipt


def retained_editions(root, start, end):
    """(publication day, table) of the edition files already stored locally."""
    base = Path(root) / "data/raw/eia/snapshots"
    order = list(TABLES)
    found = (
        (path.name.rsplit("_", 1)[1], path.name.split("_")[1])
        for path in base.glob("wpsr_*_????-??-??")
    )
    return sorted(
        (
            (day, table)
            for day, table in found
            if table in TABLES and start <= day <= end
        ),
        key=lambda item: (item[0], order.index(item[1])),
    )


def import_files(root, day, paths):
    """Retain manually downloaded files of the edition published on ``day``, after checking each of them."""
    checked = []
    for path in map(Path, paths):
        content = path.read_bytes()
        if path.suffix.lower() in (".php", ".html", ".htm"):
            name = "issue"
            if not re.search(rb"Data for week ending", content):
                raise ValueError(f"{path.name} is not a WPSR issue page")
        else:
            name = path.stem
            if name not in TABLES:
                raise ValueError(
                    f"{path.name}: expected {', '.join(t + '.csv' for t in TABLES)} or the issue page"
                )
            parse_edition(content, day, name)
        url = edition_url(day, name)
        dataset = f"wpsr_{name}_{day}"
        retained = _local_edition(root, dataset, url)
        if retained and retained[0] != content:
            raise ValueError(
                f"A different {dataset} is already retained; review it first"
            )
        checked.append((dataset, content, url))
    for dataset, content, url in checked:
        capture(root, "eia", dataset, content, url)


def sync(root, start, end, apply):
    """Publish the retained editions of a date range that are not in the vintage store yet."""
    root = Path(root)
    with locked(root, "wpsr_archive") if apply else nullcontext():
        return _sync(root, start, end, apply)


def _sync(root, start, end, apply):
    db = Database(root)
    series = {}
    for row in db.execute(
        """SELECT id, unit, source_series_id FROM series
        WHERE source='EIA' AND source_series_id IN (SELECT unnest(?))""",
        [list(SERIES_UNITS)],
    ).fetchall():
        code = row["source_series_id"]
        if code in series or row["unit"] != SERIES_UNITS[code]:
            raise ValueError(
                f"Expected one EIA series in the configured unit for {code}"
            )
        series[code] = row["id"]
    if SERIES not in series:
        raise ValueError("The EIA commercial crude stock series is missing")
    existing = {
        tuple(row)
        for row in db.execute(
            "SELECT series_id, publication_date FROM historical_vintages WHERE source_dataset IN (SELECT unnest(?)) AND availability_quality=?",
            [list(SOURCES), QUALITY],
        ).fetchall()
    }
    editions = retained_editions(root, start, end)
    if not editions:
        raise ValueError("No retained WPSR editions in this range; import them first")
    added, gaps, checked = 0, [], 0
    staged = []
    for day, table in editions:
        pending = {
            code: sid
            for code, sid in series.items()
            if code in TABLES[table] and (sid, day) not in existing
        }
        if not pending:
            continue
        try:
            content, receipt = _local_edition(
                root, f"wpsr_{table}_{day}", edition_url(day, table)
            )
            period, values = parse_edition(content, day, table)
            if (
                table != "psw02.2"
                and (date.fromisoformat(day) - date.fromisoformat(period)).days > 7
            ):
                issue = _local_edition(
                    root, f"wpsr_issue_{day}", edition_url(day, "issue")
                )
                if not issue:
                    raise ValueError(
                        "Released over 7 days after its week; import the issue page too"
                    )
                if not _issue_matches(issue[0], period, day):
                    raise ValueError("CSV reference period differs from issue")
        except (ValueError, KeyError, IndexError, OSError) as exc:
            gaps.append(dict(publication_date=day, table=table, error=str(exc)))
            continue
        checked += 1
        if not apply:
            continue
        sha = receipt["raw_sha256"]
        source = f"EIA/WPSR/{table}"
        for code, sid in pending.items():
            if code not in values:
                gaps.append(
                    dict(
                        publication_date=day,
                        series=code,
                        error="No matching weekly row",
                    )
                )
                continue
            original, value = values[code]
            staged.append(
                (
                    sid,
                    period,
                    value,
                    original,
                    SERIES_UNITS[code],
                    day,
                    day,
                    QUALITY,
                    source,
                    receipt["first_seen_at"],
                    receipt["raw_path"],
                    sha,
                    digest([sid, period, original, day, source, sha]),
                    day,
                )
            )
            existing.add((sid, day))
        if len(staged) >= 182:
            added += _insert_vintages(db, staged)
            staged.clear()
    added += _insert_vintages(db, staged)
    return dict(
        editions=len({day for day, _ in editions}),
        checked=checked,
        added=added,
        series=sorted(series),
        gaps=gaps,
    )


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--import-edition",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="Import browser downloads of the edition published on this day",
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="With --import-edition: psw02.2.csv, table1.csv, table9.csv or the issue page",
    )
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if bool(args.import_edition) != bool(args.files):
        parser.error("--import-edition and its files are used together")
    if args.import_edition:
        day = str(args.import_edition)
        import_files(ROOT, day, args.files)
        result = sync(ROOT, day, day, True)
    elif args.start:
        result = sync(ROOT, str(args.start), str(args.end), args.apply)
    else:
        parser.error("--import-edition or --start is required")
    print(json.dumps(result))
    if args.import_edition and not result["checked"] and result["gaps"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
