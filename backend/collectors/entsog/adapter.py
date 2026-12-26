"""Explicit point identities and strict complete-component corridor derivations."""

import json
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from backend.markets.energy.countries import country
from backend.markets.energy.models import Series, Observation, digest
from backend.markets.energy.units import convert
from backend.collectors.entsog.client import INDICATORS
from backend.collectors.entsog.quality import collection_days, observation_status

FIELDS = {
    "Physical Flow": "pipeline_flow",
    "Nomination": "pipeline_flow",
    "Firm Technical": "capacity",
}
UNITS = {"kWh/d", "MWh/d", "GWh/d", "kWh/h", "MWh/h"}


def flag(value):
    return value in (True, 1, "1", "true", "True")


def config_validate(config):
    points = {p["id"]: p for p in config["points"]}
    operators = {o["id"] for o in config["operators"]}
    pipelines = {p["id"]: p["name"] for p in config["pipelines"]}
    if len(pipelines) != len(config["pipelines"]) or len(operators) != len(
        config["operators"]
    ):
        raise ValueError("Duplicate canonical operator or pipeline")
    if not points or len(points) != len(config["points"]):
        raise ValueError("Empty or duplicate point configuration")
    seen = set()
    for p in points.values():
        key = (p["operator_id"], p["point_key"], p["direction"])
        if (
            key in seen
            or p["direction"] not in ("entry", "exit")
            or p["operator_id"] not in operators
        ):
            raise ValueError("Duplicate or invalid operator/point/direction")
        seen.add(key)
        if pipelines.get(p["pipeline_id"]) != p["pipeline"]:
            raise ValueError("Unknown canonical pipeline mapping")
        if p["source_point_direction"] != "".join(key):
            raise ValueError("Source point-direction does not match raw identifiers")
        for field in ("origin_country", "destination_country"):
            if p[field] is not None and country(p[field])["iso2"] != p[field]:
                raise ValueError("Use canonical ISO2 geography")
    for p in points.values():
        if p.get("physical_flow_alias_of"):
            canonical = points.get(p["physical_flow_alias_of"])
            if (
                not canonical
                or p.get("aggregate_eligible", True)
                or canonical.get("physical_flow_alias_of")
                or (
                    p.get("crossing_id", p["point_key"])
                    != canonical.get("crossing_id", canonical["point_key"])
                    or (p["origin_country"], p["destination_country"])
                    != (canonical["origin_country"], canonical["destination_country"])
                )
            ):
                raise ValueError(
                    "Physical-flow aliases require a canonical reporter for the same route and exclusion from totals"
                )
        for field in ("valid_from", "valid_to"):
            if p.get(field):
                date.fromisoformat(p[field])
        if (
            p.get("valid_from")
            and p.get("valid_to")
            and p["valid_from"] > p["valid_to"]
        ):
            raise ValueError("Invalid point validity interval")
    if config.get("country_aggregates"):
        crossings = {}
        for p in points.values():
            if not p.get("aggregate_eligible", True):
                continue
            key = (
                p.get("crossing_id", p["point_key"]),
                p["origin_country"],
                p["destination_country"],
            )
            for other in crossings.get(key, []):
                if max(
                    p.get("valid_from") or "0001-01-01",
                    other.get("valid_from") or "0001-01-01",
                ) <= min(
                    p.get("valid_to") or "9999-12-31",
                    other.get("valid_to") or "9999-12-31",
                ):
                    raise ValueError(
                        "Country/partner totals cannot sum overlapping reporting sides of a crossing"
                    )
            crossings.setdefault(key, []).append(p)
    seen = set()
    for corridor in config["corridors"]:
        members = corridor["components"]
        if (
            corridor["id"] in seen
            or not members
            or len(set(members)) != len(members)
            or not set(members) <= points.keys()
        ):
            raise ValueError(
                "Corridors require unique, explicitly configured component points"
            )
        # Two reporting sides of a point cannot be added to the same gross corridor.
        keys = [points[p].get("crossing_id", points[p]["point_key"]) for p in members]
        if len(keys) != len(set(keys)):
            raise ValueError(
                "A corridor cannot sum both sides/directions of a crossing"
            )
        seen.add(corridor["id"])
    if (
        not isinstance(config.get("batch_size", 24), int)
        or config.get("batch_size", 24) < 1
    ):
        raise ValueError("ENTSOG batch_size must be positive")
    date.fromisoformat(config["start_date"])
    if tuple(config["indicators"]) != INDICATORS:
        raise ValueError("Unexpected indicator scope")
    return config


def instant(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("ENTSOG timestamps require an explicit timezone")
    return parsed.astimezone(timezone.utc)


def expand_intervals(rows, start, end):
    """Bound constant daily-rate intervals locally instead of API periodize=1.

    Responses use CET/CEST (observed meta.timezone=CET), irrespective of the WET
    input filter. Preserve the original interval alongside each expanded gas day.
    Long capacity intervals can cover a full physical gas day even when their
    initial commissioning boundary used a different hour.
    """
    zone = ZoneInfo("Europe/Brussels")
    physical = {}
    for row in rows:
        if row.get("indicator") == "Physical Flow":
            a, b = instant(row["periodFrom"]), instant(row["periodTo"])
            if 23 <= (b - a).total_seconds() / 3600 <= 25:
                key = (
                    row["operatorKey"],
                    row["pointKey"],
                    row["directionKey"],
                    row["periodFrom"][:10],
                )
                physical.setdefault(key, []).append((a, b))
    for row in rows:
        a, b = instant(row["periodFrom"]), instant(row["periodTo"])
        if (b - a).total_seconds() <= 25 * 3600:
            yield row
            continue
        source = datetime.fromisoformat(row["periodFrom"])
        if source.utcoffset() != a.astimezone(zone).utcoffset():
            raise ValueError("Unexpected ENTSOG output timezone for interval expansion")
        local = a.astimezone(zone)
        begin = max(start, local.date().isoformat())
        finish = min(end, b.astimezone(zone).date().isoformat())
        for day in days(begin, finish):
            current = date.fromisoformat(day)
            left = datetime.combine(current, local.time(), zone)
            right = datetime.combine(current + timedelta(days=1), local.time(), zone)
            if row["indicator"] == "Firm Technical":
                candidates = physical.get(
                    (row["operatorKey"], row["pointKey"], row["directionKey"], day), []
                )
                if (
                    len(set(candidates)) == 1
                    and a <= candidates[0][0]
                    and candidates[0][1] <= b
                ):
                    left, right = (d.astimezone(zone) for d in candidates[0])
            if (
                a <= left.astimezone(timezone.utc)
                and right.astimezone(timezone.utc) <= b
            ):
                yield dict(
                    row,
                    periodFrom=left.isoformat(),
                    periodTo=right.isoformat(),
                    _originalPeriodFrom=row["periodFrom"],
                    _originalPeriodTo=row["periodTo"],
                )


def normalize(rows, points, start, end):
    """Filter periodized overflow; preserve source gas-day labels and exact instants."""
    lookup = {(p["operator_id"], p["point_key"], p["direction"]): p for p in points}
    normalized = {}
    for row in expand_intervals(rows, start, end):
        key = (row["operatorKey"], row["pointKey"], row["directionKey"])
        if (
            key not in lookup
            or row["indicator"] not in INDICATORS
            or row["periodType"] != "day"
        ):
            raise ValueError(
                "ENTSOG returned data outside the configured point/indicator scope"
            )
        a, b = instant(row["periodFrom"]), instant(row["periodTo"])
        day = date.fromisoformat(row["periodFrom"][:10]).isoformat()
        # periodize=1 can expand capacity records beyond the requested date range.
        if not start <= day <= end:
            continue
        hours = (b - a).total_seconds() / 3600
        if 0 < hours < 23 and (row.get("value") in (None, "") or flag(row.get("isNA"))):
            # Historical ENTSOG daily extracts include empty sub-day placeholders,
            # notably on clock changes. They are not daily measurements or revisions.
            # Keep them in the raw archive, never replace a valid full-day report.
            continue
        if 0 < hours < 23 and row["indicator"] != "Physical Flow":
            # Capacity that changes mid gas day is published as a partial-day
            # validity record (e.g. UA-TSO 2024-03-29 07:00-03:00). It is not a
            # daily capacity; keep it in the raw archive rather than fail the batch.
            continue
        if not 23 <= hours <= 25:
            raise ValueError(
                "Expected one gas day (23–25 hours), not an unexpanded interval"
            )
        if row["unit"] not in UNITS:
            raise ValueError(f"Unsupported ENTSOG unit: {row['unit']}")
        raw = row.get("value")
        missing = (
            raw in (None, "") or flag(row.get("isNA")) or flag(row.get("isUnlimited"))
        )
        value = None if missing else float(raw)
        if isinstance(raw, bool) or (
            value is not None and (not math.isfinite(value) or value < 0)
        ):
            raise ValueError("Invalid directional flow/capacity value")
        updated = row.get("lastUpdateDateTime")
        if updated:
            instant(updated)
        item = dict(
            point=lookup[key]["id"],
            day=day,
            indicator=row["indicator"],
            value=value,
            unit=row["unit"],
            period_from=row["periodFrom"],
            period_to=row["periodTo"],
            updated_at=updated,
            source_id=row["id"],
            raw_value=raw,
            is_na=row.get("isNA"),
            flow_status=row.get("flowStatus"),
            is_unlimited=row.get("isUnlimited"),
            operator_key=row["operatorKey"],
            point_key=row["pointKey"],
            direction=row["directionKey"],
            original_period_from=row.get("_originalPeriodFrom", row["periodFrom"]),
            original_period_to=row.get("_originalPeriodTo", row["periodTo"]),
        )
        identity = (item["point"], item["indicator"], day)
        old = normalized.get(identity)
        if old and old != item:
            old_time = (
                instant(old["updated_at"])
                if old["updated_at"]
                else datetime.min.replace(tzinfo=timezone.utc)
            )
            new_time = (
                instant(updated)
                if updated
                else datetime.min.replace(tzinfo=timezone.utc)
            )
            if old_time > new_time:
                continue
            # The latest source revision may correct both rate and gas-day bounds.
            # Equal-vintage conflicts remain unavailable instead of poisoning a
            # whole month or arbitrarily selecting one of the overlapping records.
            differs = (instant(old["period_from"]), instant(old["period_to"])) != (
                a,
                b,
            ) or (old["value"], old["unit"]) != (value, row["unit"])
            if new_time == old_time and (differs or old.get("conflicting_records")):

                def evidence(r):
                    return {
                        k: r[k]
                        for k in (
                            "source_id",
                            "value",
                            "unit",
                            "period_from",
                            "period_to",
                            "updated_at",
                        )
                    }

                candidates = old.get("conflicting_records", [evidence(old)]) + [
                    evidence(item)
                ]
                item.update(
                    value=None,
                    value_status="conflicting_source_records",
                    conflicting_records=candidates,
                )
        normalized[identity] = item
    return list(normalized.values())


def days(start, end):
    cursor = date.fromisoformat(start)
    stop = date.fromisoformat(end)
    while cursor <= stop:
        yield cursor.isoformat()
        cursor += timedelta(days=1)


def load(content):
    snapshot = json.loads(content)
    config = config_validate(snapshot["config"])
    points = {p["id"]: p for p in config["points"]}
    operators = {o["id"]: o for o in config["operators"]}
    records = {}
    for r in snapshot["records"]:
        key = (r["point"], r["indicator"], r["day"])
        if (
            key in records
            or r["point"] not in points
            or r["indicator"] not in INDICATORS
        ):
            raise ValueError("Duplicate or unconfigured normalized ENTSOG record")
        records[key] = r
    if not snapshot["windows"]:
        return
    live_days, archive_days = collection_days(snapshot)
    observed_days = sorted(
        {
            day
            for w in snapshot["windows"].values()
            for day in days(w["start"], w["end"])
        }
    )
    values = {}

    def point_value(pid, indicator, day):
        r = records.get((pid, indicator, day))
        return convert(r["value"], r["unit"], "GWh/d").value if r else None

    for pid in points:
        for indicator in INDICATORS:
            values[pid, indicator] = {
                d: point_value(pid, indicator, d) for d in observed_days
            }
    definitions = [("point", p, [p["id"]]) for p in points.values()]
    definitions += [("corridor", c, c["components"]) for c in config["corridors"]]
    if config.get("country_aggregates"):
        eligible = [p for p in points.values() if p.get("aggregate_eligible", True)]
        countries = sorted(
            {
                p[k]
                for p in eligible
                for k in ("origin_country", "destination_country")
                if p[k]
            }
        )
        for code in countries:
            for kind in ("pipeline_imports", "pipeline_exports", "lng_sendout"):
                members = [
                    p["id"]
                    for p in eligible
                    if (
                        kind == "pipeline_imports"
                        and p["origin_country"] is not None
                        and p["destination_country"] == code
                    )
                    or (kind == "pipeline_exports" and p["origin_country"] == code)
                    or (
                        kind == "lng_sendout"
                        and p["origin_country"] is None
                        and p["destination_country"] == code
                    )
                ]
                if members:
                    definitions.append(
                        (
                            "country",
                            dict(
                                id=f"{code}-{kind}",
                                name=f"{code} · {kind.replace('_', ' ')}",
                                country=code,
                                kind=kind,
                                coverage_note="Monitored receiving/sending network routes only; partial national geography. Imports and exports may include transit; neither is domestic consumption.",
                            ),
                            members,
                        )
                    )
    if config.get("country_aggregates"):
        routes = {}
        for p in points.values():
            if not p.get("aggregate_eligible", True) or p["origin_country"] is None:
                continue
            routes.setdefault(
                (p["origin_country"], p["destination_country"]), []
            ).append(p["id"])
        for (origin, destination), members in sorted(routes.items()):
            definitions.append(
                (
                    "partner",
                    dict(
                        id=f"{origin}-{destination}",
                        name=f"{origin} → {destination}",
                        origin_country=origin,
                        destination_country=destination,
                        kind="cross_border",
                        coverage_note="Monitored bilateral physical crossings; partial geography, including possible transit. Partner indicates adjacent system, not production origin.",
                    ),
                    members,
                )
            )
    for level, ent, members in definitions:
        scope_definitions = {
            m: dict(
                id=m,
                source=points[m]["source_point_direction"],
                origin=points[m]["origin_country"],
                destination=points[m]["destination_country"],
                crossing=points[m].get("crossing_id", points[m]["point_key"]),
                kind=points[m].get("kind"),
            )
            for m in members
        }
        scope_signatures = {}
        countries = sorted(
            {
                points[m][k]
                for m in members
                for k in ("origin_country", "destination_country")
                if points[m][k]
            }
        )
        base = dict(
            level=level,
            entity_id=ent["id"],
            name=ent["name"],
            component_ids=members,
            components=[
                dict(points[m], operator=operators[points[m]["operator_id"]])
                for m in members
            ],
            countries=countries,
            coverage_note=ent.get("coverage_note", ent.get("note", "")),
            kind=ent.get(
                "kind",
                "lng_sendout"
                if ent.get("origin_country", "unknown") is None
                else "cross_border",
            ),
            definition_hash=digest([points[m] for m in members]),
            source_url="https://transparency.entsog.eu/",
            availability="Daily source gas-day labels; original offset timestamps retained. Retrieval is not publication time.",
        )
        for indicator in (*INDICATORS, "Capacity utilization"):
            observations = []
            for day in observed_days:
                active = [
                    m
                    for m in members
                    if (
                        not points[m].get("valid_from")
                        or points[m]["valid_from"] <= day
                    )
                    and (not points[m].get("valid_to") or day <= points[m]["valid_to"])
                ]
                scope = tuple(sorted(active))
                if scope not in scope_signatures:
                    scope_signatures[scope] = digest(
                        [scope_definitions[m] for m in scope]
                    )
                inputs = [
                    values[
                        m, indicator if indicator in INDICATORS else "Physical Flow"
                    ][day]
                    for m in active
                ]
                complete = bool(active) and all(v is not None for v in inputs)
                value = sum(inputs) if complete else None
                unit = "GWh/d"
                raw_value, raw_unit = value, unit
                native = (
                    records.get((members[0], indicator, day))
                    if level == "point" and active
                    else None
                )
                if native:
                    raw_value, raw_unit = native["value"], native["unit"]
                if indicator == "Capacity utilization":
                    unit = raw_unit = "%"
                    caps = [values[m, "Firm Technical"][day] for m in active]
                    aligned = all(
                        (f := records.get((m, "Physical Flow", day)))
                        and (c := records.get((m, "Firm Technical", day)))
                        and (instant(f["period_from"]), instant(f["period_to"]))
                        == (instant(c["period_from"]), instant(c["period_to"]))
                        for m in active
                    )
                    capacity_eligible = all(
                        points[m].get("utilization_eligible", True) for m in active
                    )
                    value = (
                        100 * sum(inputs) / sum(caps)
                        if complete
                        and aligned
                        and capacity_eligible
                        and all(c is not None and c > 0 for c in caps)
                        else None
                    )
                    raw_value = value
                reported = sum(v is not None for v in inputs)
                if indicator == "Capacity utilization":
                    reported = sum(
                        1
                        for m in active
                        if (f := records.get((m, "Physical Flow", day)))
                        and (c := records.get((m, "Firm Technical", day)))
                        and points[m].get("utilization_eligible", True)
                        and f["value"] is not None
                        and c["value"] is not None
                        and c["value"] > 0
                        and (instant(f["period_from"]), instant(f["period_to"]))
                        == (instant(c["period_from"]), instant(c["period_to"]))
                    )
                metadata = dict(
                    component_count=len(active),
                    reported_components=reported,
                    coverage_pct=100 * reported / len(active) if active else 0,
                    coverage_signature=scope_signatures[scope],
                    coverage_status="complete" if value is not None else "partial",
                    reported_subtotal=sum(v for v in inputs if v is not None)
                    if any(v is not None for v in inputs)
                    and indicator != "Capacity utilization"
                    else None,
                    expected_component_ids=active,
                    derived=level != "point" or indicator == "Capacity utilization",
                    input_ids=[
                        records[m, i, day]["source_id"]
                        for m in active
                        for i in (
                            ("Physical Flow", "Firm Technical")
                            if indicator == "Capacity utilization"
                            else (indicator,)
                        )
                        if (m, i, day) in records
                    ],
                )
                source_indicator = (
                    "Physical Flow"
                    if indicator == "Capacity utilization"
                    else indicator
                )
                statuses = [
                    observation_status(
                        points[m],
                        day,
                        records.get((m, source_indicator, day)),
                        live_days,
                        archive_days if source_indicator == "Physical Flow" else None,
                    )
                    for m in active
                ]
                metadata["uncollected_components"] = sum(
                    s == "not_collected" for s in statuses
                )
                metadata["collection_status"] = (
                    "not_collected"
                    if statuses and all(s == "not_collected" for s in statuses)
                    else "partial_collection"
                    if "not_collected" in statuses
                    else "collected"
                )
                if native:
                    metadata["native"] = native
                    metadata["value_status"] = native.get(
                        "value_status",
                        "reported" if value is not None else "source_null_or_exemption",
                    )
                elif level == "point":
                    metadata["value_status"] = observation_status(
                        points[members[0]], day, native, live_days, archive_days
                    )
                if indicator == "Capacity utilization":
                    metadata["capacity_status"] = (
                        "operator_share_not_whole_flow_capacity"
                        if not capacity_eligible
                        else "matched_positive_technical_capacity"
                        if value is not None
                        else "missing_nonpositive_or_unaligned_capacity"
                    )
                observations.append(
                    Observation(
                        day,
                        value,
                        raw_value,
                        raw_unit,
                        {},
                        source_updated_at=native.get("updated_at") if native else None,
                        metadata=metadata,
                    )
                )
            p = points[members[0]] if level == "point" else None
            yield (
                Series(
                    "ENTSOG",
                    f"{level}/{ent['id']}/{indicator}",
                    p["destination_country"] if p else ent.get("country"),
                    "gas",
                    "natural_gas",
                    "utilization"
                    if indicator == "Capacity utilization"
                    else FIELDS[indicator],
                    "daily",
                    "%" if indicator == "Capacity utilization" else "GWh/d",
                    f"{ent['name']} · {indicator}",
                    region="Europe",
                    origin_country=p["origin_country"]
                    if p
                    else ent.get("origin_country"),
                    destination_country=p["destination_country"]
                    if p
                    else ent.get("destination_country"),
                    scope=f"entsog:{level}:{ent['id']}:{indicator}",
                    stale_after_days=3,
                    metadata=dict(base, indicator=indicator),
                ),
                observations,
            )


def flow_summary(points):
    """Require complete calendar windows and unchanged point membership."""
    if not points:
        return None
    lookup = {p["date"]: p for p in points}
    last = points[-1]
    end = date.fromisoformat(last["date"])
    signature = last.get("metadata", {}).get("coverage_signature")

    def comparable(p):
        return (
            p is not None
            and p.get("metadata", {}).get("coverage_signature") == signature
        )

    def window(n):
        samples = [lookup.get((end - timedelta(days=i)).isoformat()) for i in range(n)]
        valid = [
            p["value"] for p in samples if comparable(p) and p["value"] is not None
        ]
        return dict(
            value=sum(valid) / n if len(valid) == n else None,
            sample_count=len(valid),
            expected_count=n,
            completeness_pct=100 * len(valid) / n,
        )

    seven, thirty = window(7), window(30)
    try:
        prior = lookup.get(end.replace(year=end.year - 1).isoformat())
    except ValueError:
        prior = None
    year = prior["value"] if comparable(prior) else None
    current = last["value"]
    metadata = last.get("metadata", {})
    last_complete = next(
        (p for p in reversed(points) if comparable(p) and p["value"] is not None), None
    )
    periods = []
    for p in points:
        scope = p.get("metadata", {}).get("coverage_signature")
        previous_end = date.fromisoformat(periods[-1]["end"]) if periods else None
        today = date.fromisoformat(p["date"])
        if previous_end and today > previous_end + timedelta(days=1):
            periods.append(
                dict(
                    start=(previous_end + timedelta(days=1)).isoformat(),
                    end=(today - timedelta(days=1)).isoformat(),
                    scope=None,
                    numeric_days=0,
                    status="not_collected",
                )
            )
        if (
            not periods
            or periods[-1]["scope"] != scope
            or periods[-1]["status"] == "not_collected"
        ):
            periods.append(
                dict(
                    start=p["date"],
                    end=p["date"],
                    scope=scope,
                    component_count=p.get("metadata", {}).get("component_count"),
                    numeric_days=0,
                    status="partial",
                )
            )
        period = periods[-1]
        period["end"] = p["date"]
        period["numeric_days"] += p["value"] is not None
    for period in periods:
        period["calendar_days"] = (
            date.fromisoformat(period["end"]) - date.fromisoformat(period["start"])
        ).days + 1
        if period["status"] != "not_collected":
            period["status"] = (
                "complete"
                if period["numeric_days"] == period["calendar_days"]
                else "partial"
            )
    span = (end - date.fromisoformat(points[0]["date"])).days + 1
    numeric = sum(p["value"] is not None for p in points)
    return dict(
        date=last["date"],
        current=current,
        average_7d=seven["value"],
        average_30d=thirty["value"],
        window_7d=seven,
        window_30d=thirty,
        coverage_pct=metadata.get("coverage_pct"),
        reported_components=metadata.get("reported_components"),
        component_count=metadata.get("component_count"),
        coverage_status=metadata.get("coverage_status"),
        reported_subtotal=metadata.get("reported_subtotal"),
        capacity_status=metadata.get("capacity_status"),
        value_status=metadata.get("value_status"),
        collection_status=metadata.get("collection_status"),
        last_complete=dict(date=last_complete["date"], value=last_complete["value"])
        if last_complete
        else None,
        history=dict(
            first_date=points[0]["date"],
            last_date=last["date"],
            calendar_days=span,
            numeric_days=numeric,
            completeness_pct=100 * numeric / span,
            periods=periods,
        ),
        yoy_pct=(current - year) / abs(year) * 100
        if current is not None and year
        else None,
        yoy_comparable=comparable(prior),
    )
