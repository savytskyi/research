"""Shared, time-bounded GFW vessel classification; legacy rules retained for replay."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone


def timestamp(value):
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("Timestamp must include timezone")
    return d.astimezone(timezone.utc)


def observation_bounds(value):
    if isinstance(value, int):
        return timestamp(f"{value}-01-01T00:00:00Z"), timestamp(
            f"{value + 1}-01-01T00:00:00Z"
        )
    if len(value) == 10:
        start = timestamp(value + "T00:00:00Z")
        return start, start + timedelta(days=1)
    start = timestamp(value)
    return start, start


def valid_identity_period(row, observation):
    """Undated current identity is not evidence of historical vessel type."""
    start, end = observation_bounds(observation)
    try:
        first = timestamp(row["transmissionDateFrom"].replace(" UTC", "+00:00"))
        last = timestamp(row["transmissionDateTo"].replace(" UTC", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return False
    return first <= start and end <= last


def classify(native, identity, vessel_id, observation):
    """Exact source labels, time-bounded AIS and explicitly linked registry classes."""
    start, _ = observation_bounds(observation)
    year = start.year
    candidates = []
    for key in ("vessel_type", "vesselType", "shiptype"):
        if native.get(key):
            candidates.append((key, str(native[key])))
    records = identity.get("selfReportedInfo", [])
    if isinstance(records, dict):
        records = [records]
    selected = []
    for i, row in enumerate(records):
        if row.get("id") != vessel_id:
            continue
        yearly = row.get("shiptypesByYear", [])
        annual = [r["shiptype"] for r in yearly if year in r.get("years", [])]
        applicable = valid_identity_period(row, observation)
        if applicable or annual:
            selected.append(row)
        labels = (
            annual
            if yearly
            else ([row["shiptype"]] if applicable and row.get("shiptype") else [])
        )
        candidates.extend((f"selfReportedInfo[{i}].shiptype", str(v)) for v in labels)
    # Official combinedSourcesInfo links registry classes to a GFW vessel ID
    # and supplies yearFrom/yearTo. Do not fuzzy-match registry names or lengths.
    for i, combined in enumerate(identity.get("combinedSourcesInfo", [])):
        if combined.get("vesselId") != vessel_id:
            continue
        for j, entry in enumerate(combined.get("registryVesselClass", [])):
            try:
                applicable = int(entry["yearFrom"]) <= year <= int(entry["yearTo"])
            except (KeyError, TypeError, ValueError):
                applicable = False
            if applicable and entry.get("source") == "REGISTRY":
                candidates.extend(
                    (f"combinedSourcesInfo[{i}].registryVesselClass[{j}]", label)
                    for label in str(entry.get("value", "")).split("|")
                    if label
                )
    aliases = {
        "tanker": "",
        "oil tanker": "",
        "crude oil tanker": "crude_tanker",
        "crude tanker": "crude_tanker",
        "vlcc": "VLCC",
        "suezmax": "Suezmax",
        "aframax": "Aframax",
    }
    canonical = lambda v: v.strip().lower().replace("_", " ").replace("-", " ")
    recognized = [
        (k, v, aliases[canonical(v)]) for k, v in candidates if canonical(v) in aliases
    ]
    other = [
        v
        for _, v in candidates
        if canonical(v) not in aliases
        and canonical(v) not in ("unknown", "other", "other non fishing", "non fishing")
    ]
    subtypes = {s for _, _, s in recognized if s}
    category = "tanker" if recognized and not other else "unknown"
    subtype = (
        next(iter(subtypes)) if category == "tanker" and len(subtypes) == 1 else ""
    )
    info = selected[0] if len(selected) == 1 else {}
    return category, subtype, candidates, info


def legacy_vessel_info(vessel, observation, identity):
    vid = str(vessel.get("id") or "")
    if not vid:
        raise ValueError("GFW presence lacks vessel ID")
    native = dict(vessel)
    # Event `type` is a vessel classification, not the outer event type.
    if vessel.get("type"):
        native["vessel_type"] = vessel["type"]
    # GFW's broad Cargo model class includes tankers. Retain it as provenance,
    # but it cannot contradict an explicit, time-valid tanker identity label.
    broad = {"cargo", "other", "na", "non fishing", "other non fishing", "unknown"}
    coarse = []
    for key in ("vessel_type", "vesselType", "shiptype"):
        label = (
            str(native.get(key, "")).lower().replace("_", " ").replace("-", " ").strip()
        )
        if label in broad:
            coarse.append((key, str(native.pop(key))))
    category, subtype, evidence, info = classify(native, identity, vid, observation)
    year = timestamp(
        observation + "T00:00:00Z" if len(observation) == 10 else observation
    ).year
    combined_labels = []
    for combined in identity.get("combinedSourcesInfo", []):
        if combined.get("vesselId") != vid:
            continue
        for entry in combined.get("shiptypes", []):
            try:
                valid = int(entry["yearFrom"]) <= year <= int(entry["yearTo"])
            except (KeyError, TypeError, ValueError):
                valid = False
            if valid and entry.get("name"):
                label = str(entry["name"])
                if label.lower().replace("_", " ") not in broad:
                    combined_labels.append(label)
                else:
                    coarse.append(("combinedSourcesInfo.shiptypes", label))
    # Current live identity responses use dated `shiptypes[].name` rather than
    # the older selfReportedInfo.shiptypesByYear shape. Only explicit labels count.
    if combined_labels:
        classifications = [
            classify({"vessel_type": label}, {}, vid, observation)[0]
            for label in combined_labels
        ]
        if (
            all(value == "tanker" for value in classifications)
            and category == "unknown"
            and not evidence
        ):
            category = "tanker"
        elif category == "tanker" and any(
            value != "tanker" for value in classifications
        ):
            category, subtype = "unknown", ""
        evidence.extend(
            ("combinedSourcesInfo.shiptypes", label) for label in combined_labels
        )
    # Known non-tanker labels stay identifiable; conflicts stay unknown.
    raw = [str(value) for _, value in evidence + coarse]
    if category == "unknown" and raw:
        labels = {v.lower().replace("_", " ").replace("-", " ").strip() for v in raw}
        known = labels & {
            "fishing",
            "carrier",
            "bunker",
            "passenger",
            "seismic vessel",
            "support",
            "research",
            "gear",
        }
        if len(labels) == 1 and len(known) == 1:
            category = next(iter(known)).replace(" ", "_")
    return {
        "id": vid,
        "name": vessel.get("name")
        or vessel.get("shipName")
        or info.get("shipname")
        or "",
        "mmsi": str(
            vessel.get("ssvid") or vessel.get("mmsi") or info.get("ssvid") or ""
        ),
        "imo": str(vessel.get("imo") or info.get("imo") or ""),
        "vessel_type": category,
        "vessel_subtype": subtype,
        "flag_country": vessel.get("flag") or info.get("flag") or "",
        "raw_types": raw,
        "classification": [list(item) for item in evidence],
        "coarse_classification": [list(item) for item in coarse],
    }


def vessel_info(vessel, observation, identity):
    """Coarse labels do not veto explicit dated types or exclude tankers."""
    cleaned = deepcopy(identity)
    broad = {
        "cargo",
        "other",
        "na",
        "non fishing",
        "other non fishing",
        "unknown",
        "bunker",
    }
    canonical = lambda value: (
        str(value).lower().replace("_", " ").replace("-", " ").strip()
    )
    coarse = []
    native = dict(vessel)
    for key in ("type", "vessel_type", "vesselType", "shiptype"):
        if canonical(native.get(key, "")) in broad:
            coarse.append((key, str(native.pop(key))))
    reported = cleaned.get("selfReportedInfo", [])
    if isinstance(reported, dict):
        reported = [reported]
        cleaned["selfReportedInfo"] = reported
    year = timestamp(
        observation + "T00:00:00Z" if len(observation) == 10 else observation
    ).year
    for entry in reported:
        if entry.get("id") != vessel["id"]:
            continue
        if canonical(entry.get("shiptype", "")) in broad:
            if valid_identity_period(entry, observation):
                coarse.append(("selfReportedInfo.shiptype", str(entry["shiptype"])))
            entry.pop("shiptype", None)
        kept = []
        for annual in entry.get("shiptypesByYear", []):
            if canonical(annual.get("shiptype", "")) in broad:
                if year in annual.get("years", []):
                    coarse.append(
                        ("selfReportedInfo.shiptypesByYear", str(annual["shiptype"]))
                    )
            else:
                kept.append(annual)
        if "shiptypesByYear" in entry:
            entry["shiptypesByYear"] = kept
    for linked in cleaned.get("combinedSourcesInfo", []):
        if linked.get("vesselId") != vessel["id"]:
            continue
        for entry in linked.get("shiptypes", []):
            if canonical(entry.get("name", "")) == "bunker":
                try:
                    applicable = int(entry["yearFrom"]) <= year <= int(entry["yearTo"])
                except (KeyError, TypeError, ValueError):
                    applicable = False
                if applicable:
                    coarse.append(("combinedSourcesInfo.shiptypes", str(entry["name"])))
                entry["name"] = "OTHER"
        for entry in linked.get("registryVesselClass", []):
            entry["value"] = "|".join(
                label
                for label in str(entry.get("value", "")).split("|")
                if canonical(label) not in broad
            )
    result = legacy_vessel_info(native, observation, cleaned)
    result["raw_types"].extend(value for _, value in coarse)
    result["coarse_classification"].extend([list(item) for item in coarse])
    # Absence is never the literal identifier "None".
    if result["imo"] == "None":
        result["imo"] = ""
    return result


def vessel_info_v3(vessel, observation, identity):
    """Preserve explicit subtypes and dated dimensions; size never determines type."""
    result = vessel_info(vessel, observation, identity)
    if result["vessel_type"] == "tanker":
        subtypes = {
            classify({"vessel_type": label}, {}, result["id"], observation)[1]
            for _, label in result["classification"]
        }
        subtypes.discard("")
        result["vessel_subtype"] = next(iter(subtypes)) if len(subtypes) == 1 else ""
    dimensions = []
    for section in ("selfReportedInfo", "registryInfo"):
        entries = identity.get(section, [])
        if isinstance(entries, dict):
            entries = [entries]
        for entry in entries:
            if entry.get("id") != result["id"] or not valid_identity_period(
                entry, observation
            ):
                continue
            fields = {
                key: entry[key]
                for key in ("lengthM", "widthM", "tonnageGt")
                if type(entry.get(key)) in (int, float) and entry[key] > 0
            }
            if fields:
                dimensions.append(
                    {
                        "source": section,
                        "values": fields,
                        "valid_from": entry["transmissionDateFrom"],
                        "valid_to": entry["transmissionDateTo"],
                    }
                )
    result["dimensions"] = dimensions
    result["classification_confidence"] = (
        "explicit_source_label" if result["vessel_type"] != "unknown" else "unresolved"
    )
    result["classification_note"] = (
        "Source label, not independent verification of vessel type or cargo."
    )
    return result
