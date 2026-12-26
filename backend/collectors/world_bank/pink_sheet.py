"""World Bank Pink Sheet monthly precious metal, grain and gas benchmarks."""

import argparse
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
import math
from urllib.parse import urlparse
from zipfile import ZipFile

import pandas as pd
from openpyxl import load_workbook


from backend.collectors.monitoring.official_store import read_json
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, merge_revisions
from backend.storage.path_io import atomic_write_csv, read_csv_if_exists
from backend.common.http import get
from backend.common.snapshots import capture

LISTING = "https://www.worldbank.org/en/research/commodity-markets"
WORKBOOK_NAME = "/related/CMO-Historical-Data-Monthly.xlsx"
DATASET = "data/clean/world_bank/pink_sheet_metals.csv"
GRAIN_DATASET = "data/clean/world_bank/pink_sheet_grains.csv"
GAS_DATASET = "data/clean/world_bank/pink_sheet_gas.csv"
STATE = "state/world_bank_pink_sheet.json"
METALS = {"gold": ("Gold", "($/troy oz)"), "silver": ("Silver", "($/troy oz)")}
GRAINS = {
    "corn": ("Maize", "($/mt)"),
    "wheat": ("Wheat, US SRW", "($/mt)"),
    "soybeans": ("Soybeans", "($/mt)"),
}

GAS = {
    "henry_hub": ("Natural gas, US", "($/mmbtu)"),
    "europe": ("Natural gas, Europe", "($/mmbtu)"),
    "japan_lng": ("Liquefied natural gas, Japan", "($/mmbtu)"),
}


class WorkbookLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        url = urlparse(href or "")
        if (
            url.scheme == "https"
            and url.netloc == "thedocs.worldbank.org"
            and not url.query
            and not url.fragment
            and url.path.startswith("/en/doc/")
            and url.path.endswith(WORKBOOK_NAME)
        ):
            self.urls.add(href)


def workbook_url(html):
    links = WorkbookLinks()
    links.feed(html)
    if len(links.urls) != 1:
        raise ValueError("Expected one World Bank Pink Sheet monthly workbook link")
    return links.urls.pop()


def parse_workbook(content, captured, requested=METALS):
    """Keep the workbook's own monthly periods, units and gaps."""
    if len(content) > 2 * 1024**2:
        raise ValueError("Pink Sheet workbook exceeds 2 MiB")
    with ZipFile(BytesIO(content)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > 64 * 1024**2:
            raise ValueError("Pink Sheet workbook exceeds 64 MiB uncompressed")
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        table = iter(book["Monthly Prices"].values)
        headers = [next(table, ()) for _ in range(6)]
        if not headers[1] or "nominal US dollars" not in str(headers[1][0]):
            raise ValueError("Missing Pink Sheet nominal-dollar basis")
        columns = {}
        for key, (name, unit) in requested.items():
            matches = [i for i, cell in enumerate(headers[4]) if cell == name]
            if (
                len(matches) != 1
                or matches[0] >= len(headers[5])
                or headers[5][matches[0]] != unit
            ):
                raise ValueError(f"Unexpected Pink Sheet column or unit for {name}")
            columns[key] = matches[0]
        expected = date(1960, 1, 1)
        output = []
        for cells in table:
            if all(cell in (None, "") for cell in cells):
                continue
            if cells[
                0
            ] != f"{expected:%Y}M{expected:%m}" or expected >= captured.replace(day=1):
                raise ValueError(
                    f"Unexpected Pink Sheet observation month {cells[0]!r}"
                )
            row = {"observation_date": expected.isoformat()}
            for metal, index in columns.items():
                cell = cells[index]
                if cell is None or str(cell).strip() in ("", "…", "..."):
                    row[metal.lower()] = None
                    continue
                value = float(cell)
                if isinstance(cell, bool) or not math.isfinite(value) or value <= 0:
                    raise ValueError(
                        f"Invalid Pink Sheet {metal} price in {expected:%Y-%m}"
                    )
                row[metal.lower()] = value
            output.append(row)
            expected = date(
                expected.year + (expected.month == 12), expected.month % 12 + 1, 1
            )
        frame = pd.DataFrame(output, columns=["observation_date", *requested])
        if any(not frame[key].notna().any() for key in requested):
            raise ValueError("Incomplete Pink Sheet benchmark history")
        return frame
    finally:
        book.close()


def sync(root=ROOT, *, full=False, request=get, now=None):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    state_path = root / STATE
    with locked(root, "world_bank_pink_sheet"):
        previous = read_json(state_path, {}) or {}
        old = read_csv_if_exists(root / DATASET)
        old_grains = read_csv_if_exists(root / GRAIN_DATASET)
        old_gas = read_csv_if_exists(root / GAS_DATASET)
        if (
            not full
            and not old.empty
            and (not old_gas.empty or previous.get("gas_error"))
            and (not old_grains.empty or previous.get("grain_columns_absent"))
            and previous.get("status") == "ok"
            and previous.get("checked_at")
        ):
            age = now - datetime.fromisoformat(previous["checked_at"])
            # A weekly run can arrive a little earlier than the previous week's finish.
            if timedelta(0) <= age < timedelta(days=6):
                return previous
        checked = now.isoformat()
        try:
            url = workbook_url(request(LISTING).text)
            content = request(url, allow_redirects=False).content
            frame = parse_workbook(content, now.date())
            # Preserve the original precious-metal sync if a workbook changes its agricultural columns.
            grains = None
            try:
                grains = parse_workbook(content, now.date(), GRAINS)
            except ValueError as exc:
                grain_error = str(exc)
            if (
                not old.empty
                and frame["observation_date"].max() < old["observation_date"].max()
            ):
                raise ValueError("Pink Sheet workbook predates stored history")
            if (
                grains is not None
                and not old_grains.empty
                and grains["observation_date"].max()
                < old_grains["observation_date"].max()
            ):
                raise ValueError("Pink Sheet grain workbook predates stored history")
            receipt = capture(
                root,
                "world_bank",
                "pink_sheet_metals",
                content,
                url,
                retrieved_at=checked,
            )
            merged, added, revised = merge_revisions(old, frame, ["observation_date"])
            if added or revised:
                atomic_write_csv(merged.sort_values("observation_date"), root / DATASET)
            if grains is not None:
                merged_grains, added_grains, revised_grains = merge_revisions(
                    old_grains, grains, ["observation_date"]
                )
                if added_grains or revised_grains:
                    atomic_write_csv(
                        merged_grains.sort_values("observation_date"),
                        root / GRAIN_DATASET,
                    )
            gas_error = None
            try:
                gas = parse_workbook(content, now.date(), GAS)
                if (
                    not old_gas.empty
                    and gas["observation_date"].max()
                    < old_gas["observation_date"].max()
                ):
                    raise ValueError("Pink Sheet gas workbook predates stored history")
                merged_gas, new_gas, revised_gas = merge_revisions(
                    old_gas, gas, ["observation_date"]
                )
                if new_gas or revised_gas:
                    atomic_write_csv(
                        merged_gas.sort_values("observation_date"), root / GAS_DATASET
                    )
            except ValueError as exc:
                gas_error = str(exc)
            state = dict(
                status="ok",
                checked_at=checked,
                last_success_at=checked,
                receipt=receipt,
                url=url,
                data_through=merged["observation_date"].max(),
                first=merged["observation_date"].min(),
                last=merged["observation_date"].max(),
                records=len(merged),
                added=added,
                revised=revised,
            )
            if gas_error:
                state["gas_error"] = gas_error
            state["gas_last_success_at"] = (
                previous.get("gas_last_success_at") if gas_error else checked
            )
            state["grain_columns_absent"] = grains is None
            if grains is None:
                state["grain_error"] = grain_error
        except Exception as exc:
            atomic_write_json(
                dict(previous, status="error", checked_at=checked, error=str(exc)),
                state_path,
            )
            raise
        atomic_write_json(state, state_path)
        return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full",
        action="store_true",
        help="Check the complete published workbook even if recently checked",
    )
    args = parser.parse_args()
    state = sync(full=args.full)
    print(
        f"World Bank Pink Sheet: data through {state['data_through']}, checked {state['checked_at']}"
    )


if __name__ == "__main__":
    main()
