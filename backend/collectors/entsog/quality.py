"""Collection evidence is distinct from whether an operator reported a value."""

from datetime import date, timedelta
from collections import Counter
from backend.markets.energy.units import convert


def collection_days(snapshot):
    points = {p["id"] for p in snapshot["config"]["points"]}
    live, archived = {p: set() for p in points}, {p: set() for p in points}
    for window in snapshot["windows"].values():
        target = archived if window.get("raw_extension") == "csv" else live
        left, right = (
            date.fromisoformat(window["start"]),
            date.fromisoformat(window["end"]),
        )
        dates = {
            (left + timedelta(days=i)).isoformat()
            for i in range((right - left).days + 1)
        }
        for pid in window.get("components", points):
            if pid in target:
                target[pid].update(dates)
    return live, archived


def observation_status(point, day, record, live, archived):
    pid = point["id"]
    if (point.get("valid_from") and day < point["valid_from"]) or (
        point.get("valid_to") and day > point["valid_to"]
    ):
        return "outside_point_validity"
    if record:
        if record.get("value_status"):
            return record["value_status"]
        return "reported" if record["value"] is not None else "source_null_or_exemption"
    if day in live[pid]:
        return "source_observation_absent"
    if archived is not None and day in archived[pid]:
        return "archive_observation_absent"
    return "not_collected"


def daily_quality(snapshot, day):
    live, archived = collection_days(snapshot)
    records = {
        (r["point"], r["day"]): r
        for r in snapshot["records"]
        if r["indicator"] == "Physical Flow"
    }
    latest = {}
    indicators = {}
    for r in snapshot["records"]:
        if r["day"] == day:
            indicators.setdefault(r["point"], set()).add(r["indicator"])
    for (pid, observed_day), r in records.items():
        if r["value"] is not None and observed_day <= day:
            latest[pid] = max(latest.get(pid, ""), observed_day)
    rows = []
    reconciliation = []
    for p in snapshot["config"]["points"]:
        if not p.get("monitor", True):
            continue
        record = records.get((p["id"], day))
        rows.append(
            dict(
                point=p["id"],
                name=p["name"],
                status=observation_status(p, day, record, live, archived),
                latest_numeric_date=latest.get(p["id"]),
                reported_indicators=sorted(indicators.get(p["id"], set())),
                source_point_direction=p["source_point_direction"],
                queried=day in live[p["id"]],
                alias_of=p.get("physical_flow_alias_of"),
            )
        )
        canonical = p.get("physical_flow_alias_of")
        if canonical:
            compared, differences = 0, []
            for offset in range(35):
                observed_day = (
                    date.fromisoformat(day) - timedelta(days=offset)
                ).isoformat()
                a, b = (
                    records.get((p["id"], observed_day)),
                    records.get((canonical, observed_day)),
                )
                if not a or not b or a["value"] is None or b["value"] is None:
                    continue
                x, y = (convert(r["value"], r["unit"], "GWh/d").value for r in (a, b))
                compared += 1
                if abs(x - y) > 1 and abs(x - y) > 0.01 * max(x, y):
                    differences.append(
                        dict(date=observed_day, alias_gwh_d=x, canonical_gwh_d=y)
                    )
            reconciliation.append(
                dict(
                    alias=p["id"],
                    canonical=canonical,
                    compared_days=compared,
                    material_disagreements=differences,
                    interpretation="Diagnostics only (>1 GWh/d and >1%). Fixed canonical reporter retained; aliases are never added, averaged or substituted.",
                )
            )
    return dict(
        date=day,
        counts=dict(Counter(r["status"] for r in rows)),
        points=rows,
        reconciliation=reconciliation,
        interpretation="Absent after a successful query is a source gap or reporting delay, not zero. Unqueried dates are collection gaps. Retired points are outside validity. Aliases do not enter totals.",
    )
