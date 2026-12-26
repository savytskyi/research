"""The latest STEO and OPEC editions as forecast context. Forecasts never vote on fundamentals."""

import json
from datetime import date

from backend.analytics.assessment.data import verified
from backend.analytics.assessment.forecasts import (
    disagreements,
    opec_analysis,
    steo_analysis,
)
from backend.analytics.supply_demand.data import InputError, steo_index
from backend.collectors.opec.publication import (
    previous_month,
    read_report,
    select_reports,
)
from backend.collectors.steo.publication import available_at, date_cutoff


def forecast_context(root, as_of, inputs, input_objects):
    """(supplemental items, analysis by source). A source that cannot be read becomes a missing item."""
    items, payloads, details = [], {}, {}
    for name, read_item, chart in (
        ("steo", steo_item, "/eia/global-balance"),
        ("opec", opec_item, "/opec"),
    ):
        try:
            item = read_item(root, as_of, inputs, input_objects, payloads, details)
            item["analysis"] = details[name]
        except (
            InputError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            StopIteration,
        ) as exc:
            item = dict(source=name, freshness="missing", note=str(exc), chart=chart)
        items.append(item)
    # An edition that was read is compared even when its own analysis failed.
    if len(payloads) == 2:
        fresh = all(item["freshness"] == "fresh" for item in items)
        details["source_disagreements"] = dict(
            current_evidence=fresh,
            rows=disagreements(payloads["steo"], payloads["opec"]),
            exclusion=None
            if fresh
            else "At least one forecast report is stale: differences are historical context, not current evidence",
        )
    return items, details


def steo_item(root, as_of, inputs, input_objects, payloads, details):
    directory = root / "data/derived/steo"
    entries, _ = steo_index(root, date_cutoff(as_of))
    if not entries:
        raise ValueError("No STEO editions available at the assessment cutoff")
    entry = entries[-1]
    older = [
        e
        for e in entries[:-1]
        if e["vintage"] == previous_month(entry["vintage"])
        and available_at(e) <= available_at(entry)
    ]
    previous_entry = older[-1] if older else None
    payload = verified(directory, entry)
    previous = verified(directory, previous_entry) if previous_entry else None
    pin_editions("steo", entry, previous_entry, inputs, input_objects)
    payloads["steo"] = payload
    month = as_of.strftime("%Y-%m")
    details["steo"] = steo_analysis(payload, previous, month)
    age, freshness = edition_age(entry, as_of)
    balance = next((r for r in details["steo"]["balances"] if r["period"] == month), {})
    return dict(
        source="STEO",
        input_key="steo",
        freshness=freshness,
        period=month,
        release=entry["released"],
        age_days=age,
        current=balance.get("implied_balance"),
        unit="mb/d",
        observations={
            "supply": balance.get("supply"),
            "consumption": balance.get("consumption"),
        },
        note="Current-month modeled total-liquids supply minus consumption; positive = implied build. Forecast/estimate context, no observed-fundamental vote.",
        chart="/eia/global-balance",
        input_sha256=entry["sha256"],
    )


def opec_item(root, as_of, inputs, input_objects, payloads, details):
    directory = root / "data/derived/opec"
    index = json.loads((directory / "index.json").read_text())
    reports, excluded = select_reports(index, date_cutoff(as_of), require_active=True)
    if not reports:
        reason = "; ".join(f"{month}: {why}" for month, why in excluded.items())
        raise ValueError(
            "No OPEC editions available at the assessment cutoff"
            + (f" ({reason})" if reason else "")
        )
    entry = list(reports.values())[-1]
    prior_month = previous_month(entry["vintage"])
    previous_entry = reports.get(prior_month)
    if previous_entry is None:
        excluded.setdefault(prior_month, "no archived edition for the comparison")
    payload = read_report(directory, entry)
    previous = None
    if previous_entry:
        try:
            previous = read_report(directory, previous_entry)
        except (OSError, ValueError, KeyError, TypeError) as error:
            excluded[prior_month] = str(error)
            previous_entry = None
    pin_editions("opec", entry, previous_entry, inputs, input_objects)
    payloads["opec"] = payload
    details["opec"] = dict(
        opec_analysis(payload, previous),
        edition_exclusions=excluded,
        previous_vintage=previous_entry["vintage"] if previous_entry else None,
    )
    age, freshness = edition_age(entry, as_of)
    secondary = [r for r in payload["production"] if r["basis"] == "secondary"]
    production = [
        r for r in secondary if r.get("country") in ("OPEC", "Total OPEC", "OPEC total")
    ]
    if not production and secondary:
        latest = max(r["period"] for r in payload["production"])
        production = [r for r in secondary if r["period"] == latest]
    return dict(
        source="OPEC",
        input_key="opec",
        freshness=freshness,
        release=entry["released"],
        age_days=age,
        observations=production,
        note="Secondary-source crude production; report freshness shown explicitly, context only. Direct communications and targets are not substituted for observed production.",
        chart="/opec",
        input_sha256=entry["sha256"],
    )


def pin_editions(name, entry, previous_entry, inputs, input_objects):
    for key, edition in ((name, entry), (name + "/previous", previous_entry)):
        if edition:
            inputs[key] = edition["sha256"]
            input_objects[key] = dict(
                directory=name, file=edition["file"], sha256=edition["sha256"]
            )


def edition_age(entry, as_of):
    age = (as_of - date.fromisoformat(entry["released"])).days
    return age, "future" if age < 0 else "stale" if age > 45 else "fresh"
