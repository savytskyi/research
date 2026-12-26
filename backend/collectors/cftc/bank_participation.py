"""Store CFTC gold and silver Bank Participation report editions."""

import argparse
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import pandas as pd

from backend.common.common import ROOT
from backend.storage.path_io import atomic_write_csv, read_csv_if_exists
from backend.common.file_lock import locked
from backend.common.http import get
from backend.common.snapshots import capture

INDEX = "https://www.cftc.gov/MarketReports/BankParticipationReports/index.htm"
LINK = re.compile(r"/MarketReports/BankParticipation/dea[a-z]{3}\d{2}([fo])", re.I)
MARKETS = {"CMX GOLD": "GC", "CMX SILVER": "SI"}
FUTURES = ("banks", "long", "long_percent", "short", "short_percent", "open_interest")
OPTIONS = (
    "banks",
    "long_calls",
    "long_calls_percent",
    "short_calls",
    "short_calls_percent",
    "call_open_interest",
    "long_puts",
    "long_puts_percent",
    "short_puts",
    "short_puts_percent",
    "put_open_interest",
)


def parse(content):
    soup = BeautifulSoup(content, "html.parser")
    match = re.search(
        r"REPORT\s+DATE\s*:\s*(\d{1,2}/\d{1,2}/\d{4})",
        soup.get_text(" ", strip=True),
        re.I,
    )
    if not match:
        raise ValueError("Missing Bank Participation report date")
    period = datetime.strptime(match[1], "%m/%d/%Y").date().isoformat()
    rows = [
        [c.get_text(" ", strip=True) for c in r.find_all(["td", "th"], recursive=False)]
        for r in soup.find_all("tr")
    ]
    kind = "gross_options" if any("LONG CALLS" in row for row in rows) else "futures"
    fields = OPTIONS if kind == "gross_options" else FUTURES
    if not any(
        ("LONG CALLS" if kind == "gross_options" else "LONG FUTURES") in row
        and "BANK COUNT" in row
        for row in rows
    ):
        raise ValueError("Unrecognized Bank Participation column headers")
    output = []
    for index, row in enumerate(rows):
        if not row or row[0] not in MARKETS:
            continue
        groups = [row[1:], *rows[index + 1 : index + 3]]
        if [cells[0] for cells in groups if cells] != ["U.S.", "NON U.S.", ""]:
            raise ValueError(f"Unrecognized Bank Participation rows for {row[0]}")
        for region, cells in zip(("us", "non_us", "total"), groups, strict=True):
            if len(cells) != len(fields) + 1:
                raise ValueError(
                    f"Unrecognized Bank Participation positions for {row[0]}"
                )
            record = {
                "observation_date": period,
                "market": MARKETS[row[0]],
                "bank_group": region,
            }
            for field, value in zip(fields, cells[1:], strict=True):
                value = value.replace(",", "")
                if value in ("", ".", "-", "*"):
                    record[field] = None
                elif re.fullmatch(
                    r"\d+(?:\.\d+)?" if field.endswith("_percent") else r"\d+", value
                ):
                    record[field] = (
                        float(value) if field.endswith("_percent") else int(value)
                    )
                else:
                    raise ValueError(
                        f"Unrecognized Bank Participation value in {field}"
                    )
            output.append(record)
    if {r["market"] for r in output} != set(MARKETS.values()):
        raise ValueError("Incomplete COMEX Bank Participation positions")
    return kind, output


def sync(root, cached=None):
    outputs = {}
    seen = set()
    for kind in ("futures", "gross_options"):
        path = root / "data/clean/cftc" / f"bank_participation_{kind}.csv"
        previous = read_csv_if_exists(path)
        outputs[kind] = (path, previous, [])
        if not previous.empty:
            seen.update(previous["sha256"])

    def retain(content, url):
        sha = hashlib.sha256(content).hexdigest()
        if sha in seen:
            return
        kind, rows = parse(content)
        receipt_path = capture(root, "cftc", "bank_participation", content, url)
        receipt = json.loads((root / receipt_path).read_text())
        for row in rows:
            row.update(
                sha256=sha,
                first_seen_at=receipt["first_seen_at"],
                source_url=url,
                raw_receipt=receipt_path,
            )
        outputs[kind][2].extend(rows)
        seen.add(sha)

    if cached:
        for path in sorted(cached.rglob("*.htm")):
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != path.stem:
                raise ValueError(
                    f"Invalid cached Bank Participation checksum: {path.name}"
                )
            canonical = BeautifulSoup(content, "html.parser").find(
                "link", rel="canonical"
            )
            url = canonical.get("href", "") if canonical else ""
            if not url.startswith("https://www.cftc.gov/") or not LINK.fullmatch(
                url.removeprefix("https://www.cftc.gov")
            ):
                raise ValueError(f"Missing official report URL in {path.name}")
            retain(content, url)

    index = BeautifulSoup(get(INDEX, timeout=30).content, "html.parser")
    links = list(
        dict.fromkeys(
            urljoin(INDEX, a["href"])
            for a in index.select("a[href]")
            if LINK.fullmatch(a["href"])
        )
    )
    if not links:
        raise ValueError("No Bank Participation report links found")
    known_urls = set()
    for _, previous, new in outputs.values():
        if not previous.empty:
            known_urls.update(previous["source_url"])
        known_urls.update(row["source_url"] for row in new)
    for position, url in enumerate(links):
        if position < 4 or url not in known_urls:
            retain(get(url, timeout=30).content, url)
    for kind, (path, previous, new) in outputs.items():
        if new:
            merged = pd.concat([previous, pd.DataFrame(new)], ignore_index=True)
            atomic_write_csv(
                merged.sort_values(
                    ["observation_date", "first_seen_at", "market", "bank_group"]
                ),
                path,
            )
        print(
            f"CFTC Bank Participation {kind}: {len(new)} edition rows added", flush=True
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cached", type=Path)
    args = parser.parse_args()
    with locked(ROOT, "cftc_bank_participation"):
        sync(ROOT, args.cached)
