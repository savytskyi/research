"""Audit the official inventory; admit only unambiguous physical reporting sides."""

from copy import deepcopy
from collections import defaultdict
from backend.markets.energy.countries import country


def iso(value):
    try:
        return country({"UK": "GB", "EL": "GR"}.get(value, value))["iso2"]
    except ValueError:
        return None


def identity(row):
    return row["operatorKey"] + row["pointKey"] + row["directionKey"]


def discover(config, registry, connections):
    result = deepcopy(config)
    points = {p["source_point_direction"]: p for p in result["points"]}
    cp = {r["pointKey"]: r for r in connections}
    for r in registry:
        p = points.get(identity(r))
        if p is not None:
            p.update(
                operator_eic=r.get("tsoEicCode"), point_eic=r.get("tsoItemIdentifier")
            )
            if not p.get("validity_override"):
                p.update(
                    valid_from=r.get("tpTsoValidFrom"), valid_to=r.get("tpTsoValidTo")
                )
    groups = defaultdict(list)
    audit = []
    for r in registry:
        key = identity(r)
        local, adjacent = iso(r.get("tSOCountry")), iso(r.get("adjacentCountry"))
        terminal = r.get("pointType", "").startswith("LNG Entry") and local == adjacent
        border = (
            r.get("pointType", "").startswith("Cross-Border Transmission")
            and local != adjacent
        )
        if not (terminal or border):
            continue
        reason = None
        c = cp.get(r["pointKey"], {})
        if not r.get("hasData"):
            reason = "no_reporting_obligation"
        elif not local or (border and not adjacent):
            reason = "unmapped_geography"
        elif r.get("isDoubleReporting"):
            reason = "duplicate_reporting"
        elif r.get("isPipeInPipe") or r.get("relatedPoints"):
            reason = "operator_share_requires_review"
        elif r["pointKey"].startswith("VTP-"):
            reason = "virtual_balancing_aggregate"
        elif (
            r.get("isVirtualizedOperationally")
            or c.get("commercialType") != "Physical"
            or c.get("isMacroPoint")
        ):
            reason = "virtual_aggregate_or_missing_physical_metadata"
        elif terminal and r["directionKey"] != "entry":
            reason = "reverse_terminal_direction"
        elif terminal and r["pointKey"] in config.get("excluded_lng_points", []):
            reason = "domestic_peak_shaving_or_retired_terminal"
        if reason:
            audit.append(
                dict(
                    source_point_direction=key,
                    name=r["pointLabel"],
                    reason=reason,
                    monitored=key in points and points[key].get("monitor", True),
                )
            )
            continue
        origin, destination = (
            (adjacent, local) if r["directionKey"] == "entry" else (local, adjacent)
        )
        # Same crossing + same physical direction; prefer receiving TSO. Different
        # point IDs/virtual groupings remain excluded unless explicitly reviewed.
        groups[r["pointKey"], None if terminal else origin, destination].append(r)
    operators = {o["id"] for o in result["operators"]}
    pipelines = {p["id"] for p in result["pipelines"]}
    for (pk, origin, destination), candidates in sorted(
        groups.items(), key=lambda kv: str(kv[0])
    ):
        candidates.sort(key=lambda r: (r["directionKey"] != "entry", r["operatorKey"]))
        existing = [r for r in candidates if identity(r) in points]
        chosen = existing[0] if existing else candidates[0]
        for r in candidates:
            audit.append(
                dict(
                    source_point_direction=identity(r),
                    name=r["pointLabel"],
                    reason="selected" if r is chosen else "opposite_reporting_side",
                    monitored=r is chosen,
                )
            )
        if identity(chosen) in points:
            continue
        if not config.get("inventory_add_points", True):
            audit[-len(candidates) :] = [
                dict(a, reason="outside_fixed_monitoring_scope", monitored=False)
                for a in audit[-len(candidates) :]
            ]
            continue
        # Several operators on the receiving side can be shares or duplicates.
        if sum(r["directionKey"] == chosen["directionKey"] for r in candidates) > 1:
            audit[-len(candidates) :] = [
                dict(a, reason="multiple_operators_require_review", monitored=False)
                for a in audit[-len(candidates) :]
            ]
            continue
        r = chosen
        pid = "inventory-" + identity(r).lower()
        pipeline_id = (
            "lng-terminal-grid" if origin is None else "inventory-" + pk.lower()
        )
        pipeline = "LNG terminal → grid" if origin is None else r["pointLabel"]
        if r["operatorKey"] not in operators:
            result["operators"].append(
                dict(id=r["operatorKey"], name=r["operatorLabel"])
            )
            operators.add(r["operatorKey"])
        if pipeline_id not in pipelines:
            result["pipelines"].append(dict(id=pipeline_id, name=pipeline))
            pipelines.add(pipeline_id)
        p = dict(
            id=pid,
            name=r["pointLabel"],
            operator_id=r["operatorKey"],
            point_key=pk,
            direction=r["directionKey"],
            origin_country=origin,
            destination_country=destination,
            pipeline_id=pipeline_id,
            pipeline=pipeline,
            source_point_direction=identity(r),
            kind="lng_sendout" if origin is None else "cross_border",
            crossing_id=pk,
            valid_from=r.get("tpTsoValidFrom"),
            valid_to=r.get("tpTsoValidTo"),
            operator_eic=r.get("tsoEicCode"),
            point_eic=r.get("tsoItemIdentifier"),
            note="Official inventory physical reporting side. Geographic coverage remains partial.",
        )
        result["points"].append(p)
        points[identity(r)] = p
    return result, audit


def migrate(previous, current):
    """Retain all old points and records; reject reassigning an existing identity."""
    result = deepcopy(current)
    old = {p["id"]: p for p in previous["points"]}
    for p in result["points"]:
        if (
            p["id"] in old
            and p["source_point_direction"] != old[p["id"]]["source_point_direction"]
        ):
            raise ValueError("Changing raw identity requires a new canonical point ID")
    ids = {p["id"] for p in result["points"]}
    result["points"] += [p for pid, p in old.items() if pid not in ids]
    corridor_ids = {r["id"] for r in result["corridors"]}
    result["corridors"] += [
        r for r in previous["corridors"] if r["id"] not in corridor_ids
    ]
    for field in ("operators", "pipelines"):
        ids = {r["id"] for r in result[field]}
        result[field] += [r for r in previous[field] if r["id"] not in ids]
    return result
