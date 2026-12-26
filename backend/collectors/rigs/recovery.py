"""Import official North America weekly rig counts from a locally supplied Excel workbook."""

from collections import defaultdict
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
import re

import pandas as pd
from openpyxl import load_workbook

from backend.storage.path_io import atomic_write_csv, read_csv_if_exists
from backend.common.file_lock import locked
from backend.recovery import RecoveryError

SOURCE = "Baker Hughes (official workbook)"
DATASET = "data/clean/rigs/us_rig_count_weekly.csv"
BREAKDOWNS = "data/clean/rigs/baker_hughes_weekly_breakdowns.csv"
FIELDS = ("total_rigs", "oil_rigs", "gas_rigs", "misc_rigs")
HEADER = {
    "date": ("uspublishdate", "date", "reportdate", "publishdate", "weekending"),
    "country": ("country",),
    "target": ("drillfor", "drillfortype", "drilloff"),
    "value": ("rigcountvalue", "rigcount", "countrigcount"),
    "total_rigs": ("total", "totalrigs", "ustotal"),
    "oil_rigs": ("oil", "oilrigs", "usoil"),
    "gas_rigs": ("gas", "naturalgas", "gasrigs", "usgas"),
    "misc_rigs": ("misc", "miscellaneous", "miscrigs", "usmisc"),
    "state": ("stateprovince", "state"),
    "county": ("county",),
    "basin": ("basin",),
    "location": ("location",),
    "trajectory": ("trajectory",),
}
DIMENSIONS = ("state", "county", "basin", "location", "trajectory")
COUNTRIES = {"us": "US", "usa": "US", "unitedstates": "US", "canada": "CA", "ca": "CA"}
TARGETS = {
    "oil": "oil",
    "gas": "gas",
    "naturalgas": "gas",
    "misc": "misc",
    "miscellaneous": "misc",
    "geothermal": "misc",
}


def label(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def report_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized weekly report date: {text!r}")


def count(value):
    if isinstance(value, bool):
        raise ValueError("Boolean rig count")
    number = float(str(value).replace(",", ""))
    if not number.is_integer() or number < 0:
        raise ValueError(f"Invalid rig count: {value!r}")
    return int(number)


def read_sheet(sheet):
    if re.search(r"\b(monthly|quarterly|yearly|annual)\b", sheet.title, re.I):
        return {}, {}
    rows = sheet.values
    for row in rows:
        names = [label(cell) for cell in row]
        columns = {
            field: names.index(alias)
            for field, aliases in HEADER.items()
            if (alias := next((name for name in aliases if name in names), None))
        }
        if "date" not in columns:
            continue
        direct = all(field in columns for field in FIELDS)
        detail = {"country", "target", "value"} <= columns.keys()
        if direct or detail:
            break
    else:
        return {}, {}

    summary, cells = {}, defaultdict(int)
    target_totals = defaultdict(lambda: dict.fromkeys(("oil", "gas", "misc"), 0))
    date_header = names[columns["date"]]
    if "country" not in columns and not (
        label(sheet.title).startswith("us") or date_header == "uspublishdate"
    ):
        return {}, {}
    if not direct and date_header not in {
        "uspublishdate",
        "weekending",
        "reportdate",
        "publishdate",
    }:
        return {}, {}
    for row in rows:
        day_cell = row[columns["date"]]
        if day_cell is None or label(day_cell) in {"total", "grandtotal"}:
            continue
        day = report_date(day_cell).isoformat()
        country = (
            COUNTRIES.get(label(row[columns["country"]]))
            if "country" in columns
            else "US"
        )
        if not country:
            raise ValueError(f"Unrecognized country on {day} in {sheet.title}")
        if direct:
            if country != "US":
                continue
            values = tuple(count(row[columns[field]]) for field in FIELDS)
            if values[0] != sum(values[1:]):
                raise ValueError(f"U.S. headline counts do not reconcile on {day}")
            if summary.setdefault(day, values) != values:
                raise ValueError(f"Conflicting U.S. headline counts on {day}")
            continue
        target = TARGETS.get(label(row[columns["target"]]))
        if target is None:
            raise ValueError(f"Unrecognized drilling target on {day} in {sheet.title}")
        value = count(row[columns["value"]])
        if country == "US":
            target_totals[day][target] += value
        items = tuple(
            str(row[columns[name]] or "").strip() if name in columns else ""
            for name in DIMENSIONS
        )
        cells[(day, country, target, *items)] += value
    if target_totals and not all(
        any(counts[target] > 0 for counts in target_totals.values())
        for target in ("oil", "gas")
    ):
        raise ValueError(
            f"{sheet.title}: include both U.S. oil and gas rows in the weekly detail"
        )
    for day, by_target in target_totals.items():
        counts = tuple(by_target.values())
        summary[day] = (sum(counts), *counts)
    return summary, cells


def parse_workbook(content):
    """Read weekly cell tables rather than summing monthly or presentation pivot totals."""
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    summary, breakdowns = {}, {}
    try:
        # A workbook can repeat the same source facts in more than one tab.
        for sheet in book.worksheets:
            counts, cells = read_sheet(sheet)
            for day, values in counts.items():
                if summary.setdefault(day, values) != values:
                    raise ValueError(
                        f"Workbook sheets disagree on U.S. counts for {day}"
                    )
            groups = defaultdict(dict)
            for key, value in cells.items():
                groups[key[:2]][key] = value
            for group, rows in groups.items():
                previous = breakdowns.get(group, {})
                if previous.keys() == rows.keys() and previous != rows:
                    raise ValueError(
                        f"Workbook sheets disagree on breakdowns in {sheet.title}"
                    )
                # Prefer the most detailed representation per week and country.
                # Never add overlapping summary and detail rows together.
                if _detail_rank(rows) > _detail_rank(previous):
                    breakdowns[group] = rows
    finally:
        book.close()
    if not summary:
        raise ValueError(
            "No readable U.S. weekly counts. Supply a workbook with a weekly values table or an exported NAM Weekly detail sheet."
        )
    return summary, {
        key: value for group in breakdowns.values() for key, value in group.items()
    }


def _detail_rank(rows):
    populated = {index for key in rows for index, value in enumerate(key[3:]) if value}
    return len(populated), len(rows)


def compare(existing, official):
    prior = existing.set_index("observation_date") if not existing.empty else None
    old_days = set(prior.index) if prior is not None else set()
    overlap = old_days & official.keys()
    conflicts = {}
    for day in sorted(overlap):
        previous = tuple(int(prior.at[day, field]) for field in FIELDS)
        if previous != official[day]:
            conflicts[day] = {
                "existing": dict(zip(FIELDS, previous)),
                "official": dict(zip(FIELDS, official[day])),
            }
    start, end = min(official), max(official)
    within = {day for day in old_days if start <= day <= end}
    return {
        "existing_weeks": len(old_days),
        "workbook_weeks": len(official),
        "matching_weeks": len(overlap) - len(conflicts),
        "conflicts": conflicts,
        "missing_workbook_dates": sorted(within - official.keys()),
        "existing_weeks_outside_workbook": len(old_days - within),
        "added_weeks": len(official.keys() - old_days),
    }


def publish_rows(root, upload, summary, cells):
    days = sorted(summary)
    path = root / DATASET
    existing = read_csv_if_exists(path)
    evidence = compare(existing, summary)
    captured = upload["uploaded_at"]
    prior = set(existing["observation_date"]) if not existing.empty else set()
    new = [
        {
            "source": SOURCE,
            "series": "us_rig_count_weekly",
            "observation_date": day,
            **dict(zip(FIELDS, summary[day])),
            "component_residual_rigs": 0,
            "release_date": day,
            "available_date": captured[:10],
            "availability_quality": "manual_upload",
            "downloaded_at": captured,
        }
        for day in days
        if day not in prior
    ]
    if cells:
        # Store additional source dimensions separately. An edition identifies the
        # input file and preserves conflicting versions without splicing them into national history.
        detail_path = root / BREAKDOWNS
        detail = read_csv_if_exists(detail_path)
        sha = upload["sha256"]
        if detail.empty or sha not in set(detail["workbook_sha256"]):
            fields = ("observation_date", "country", "drill_for", *DIMENSIONS)
            rows = [
                dict(
                    zip(fields, key),
                    rigs=value,
                    workbook_sha256=sha,
                    imported_at=captured,
                )
                for key, value in sorted(cells.items())
            ]
            atomic_write_csv(
                pd.concat([detail, pd.DataFrame(rows)], ignore_index=True), detail_path
            )
    if new:
        merged = pd.concat([existing, pd.DataFrame(new)], ignore_index=True)
        atomic_write_csv(
            merged.sort_values("observation_date").reset_index(drop=True), path
        )
    return evidence


class RigWorkbookAdapter:
    def __init__(self, spec):
        self.spec = spec

    def validate_period(self, period, today=None):
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period) or not (
            "1900-01" <= period <= (today or date.today()).isoformat()[:7]
        ):
            raise RecoveryError(
                "validation",
                "wrong_period",
                "Choose a reporting month in the workbook.",
            )
        return period

    def report_name(self, period):
        return f"Baker Hughes North America weekly rig count · {period}"

    def stored(self, root, period):
        # A later workbook may contain corrections or an extended range for the same task month.
        return []

    def ingest(self, root, task, upload, content, progress):
        root = Path(root)
        progress("parsing", "Reading Baker Hughes weekly rig counts")
        try:
            summary, cells = parse_workbook(content)
        except (ValueError, TypeError) as error:
            raise RecoveryError("parsing", "parse_failure", str(error)) from error
        cutoff = upload["uploaded_at"][:10]
        if max(summary) > cutoff or (cells and max(key[0] for key in cells) > cutoff):
            raise RecoveryError(
                "validation", "wrong_period", "The workbook contains future dates."
            )
        if task["period"] != "auto" and not any(
            day.startswith(task["period"] + "-") for day in summary
        ):
            raise RecoveryError(
                "validation",
                "wrong_period",
                "The workbook has no U.S. observations in the task month.",
            )
        progress(
            "publication",
            "Comparing with retained observations and publishing new dates",
        )
        with locked(root, "baker_hughes"):
            evidence = publish_rows(root, upload, summary, cells)
            from backend.markets.energy.sync import sync

            if sync(root, normalize_only=True, only_sources={"BakerHughes"}):
                raise RecoveryError(
                    "publication",
                    "publication_failure",
                    "Workbook history was saved, but catalog publication failed. Retry the upload.",
                )
        from backend.analytics.assessment import work_queue as assessment_queue

        conflicts = evidence["conflicts"]
        warnings = [
            f"{day}: retained {row['existing']}, workbook {row['official']}"
            for day, row in conflicts.items()
        ]
        if evidence["missing_workbook_dates"]:
            warnings.append(
                "Existing dates missing inside workbook range: "
                + ", ".join(evidence["missing_workbook_dates"])
            )
        try:
            assessment_queue.request(
                root, sources=["baker_hughes"], run="recovery_upload"
            )
        except OSError as error:
            warnings.append(f"Assessment refresh could not be queued: {error}")
        return {
            "message": f"Added {evidence['added_weeks']} weeks and matched {evidence['matching_weeks']}. Preserved {len(conflicts)} conflicting weeks.",
            "vintage": max(summary)[:7],
            "latest_observation": max(summary),
            "comparison": evidence,
            "breakdown_cells": len(cells),
            "warnings": warnings,
        }
