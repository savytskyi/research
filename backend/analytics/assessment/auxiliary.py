"""Audit every existing forecast vintage and spread before assessment calculation."""

import json
from datetime import datetime, timezone

from backend.analytics.assessment.calculations import finite
from backend.analytics.assessment.data import verified
from backend.collectors.opec.publication import read_report, select_reports
from backend.collectors.steo.publication import (
    date_cutoff,
    edition_entries,
    eligible,
    unresolved_edition_conflicts,
)


def summarize_rows(rows, entry, as_of):
    dates = [
        p.get("period", p.get("date")) for p in rows if p.get("period", p.get("date"))
    ]
    numeric = sum(finite(p.get("value")) for p in rows)
    return dict(
        verified=True,
        records=len(rows),
        numeric=numeric,
        null_or_invalid=len(rows) - numeric,
        first=min(dates, default=None),
        last=max(dates, default=None),
        future_release=bool(
            entry.get("released") and entry["released"] > as_of.isoformat()
        ),
        sha256=entry["sha256"],
    )


def audit_auxiliary(root, as_of, *, include_trade=True):
    records = []
    names = ("steo", "opec", "pricing")
    cutoff = min(date_cutoff(as_of), datetime.now(timezone.utc))
    for name in (*names, "petroleum_trade") if include_trade else names:
        directory = root / "data/derived" / name
        try:
            index = json.loads((directory / "index.json").read_text())
            entries = (
                edition_entries(index)
                if name == "steo"
                else index.get("vintages", index.get("series", index.get("slices", [])))
            )
            conflicts = (
                unresolved_edition_conflicts(index.get("edition_conflicts", []), cutoff)
                if name == "steo"
                else {}
            )
            if name == "opec":
                selected, excluded = select_reports(index, date_cutoff(as_of))
                entries = selected.values()
                records.extend(
                    dict(source=name, id=month, verified=False, error=reason)
                    for month, reason in excluded.items()
                )
            for entry in entries:
                record = dict(
                    source=name,
                    id=entry.get("vintage", entry.get("id")),
                    released=entry.get("released"),
                    verified=False,
                )
                if name == "steo" and not eligible(entry, cutoff):
                    record["future_release"] = True
                    records.append(record)
                    continue
                if reason := conflicts.get(record["id"]):
                    record["error"] = reason
                    records.append(record)
                    continue
                try:
                    payload = (read_report if name == "opec" else verified)(
                        directory, entry
                    )
                    if name == "steo":
                        rows = [
                            p
                            for curve in payload.get("curves", {}).values()
                            for p in curve
                        ]
                    elif name == "opec":
                        rows = payload.get("forecasts", []) + payload.get(
                            "production", []
                        )
                    elif name == "petroleum_trade":
                        rows = payload.get("rows", [])
                    else:
                        rows = payload.get("points", [])
                    record.update(summarize_rows(rows, entry, as_of))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    record["error"] = str(exc)
                records.append(record)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            records.append(dict(source=name, verified=False, error=str(exc)))
    return records
