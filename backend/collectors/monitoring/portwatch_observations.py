"""Regional PortWatch observation keys and coverage rules."""

from datetime import date

from backend.collectors.monitoring.portwatch_client import CATEGORIES
from backend.collectors.monitoring.schemas import PORTWATCH_COLUMNS


METRICS = {
    base + ("" if category == "total" else "_" + category): (
        base,
        category,
        "calls" if base == "portcalls" else "metric_tons",
    )
    for base in ("portcalls", "import", "export")
    for category in CATEGORIES
}


COLUMNS = PORTWATCH_COLUMNS


def current_rows(ledger, config):
    latest = {r["record_id"]: r for r in ledger}
    ports = {p["port_id"]: p for p in config["ports"]}
    current = sorted(
        (r for r in latest.values() if r["port_id"] in ports),
        key=lambda r: (r["port_id"], r["date"], r["source_field"]),
    )
    for r in current:
        port = ports[r["port_id"]]
        if (r["region_id"], r["port_name"], r["iso3"]) != (
            port["region_id"],
            port["port_name"],
            port["iso3"],
        ):
            raise ValueError("Current observations disagree with configured mapping")
    return current


def coverage_for(current, config, at):
    coverage = {}
    for port in config["ports"]:
        pid = port["port_id"]
        rows = [r for r in current if r["port_id"] == pid]
        days = {r["date"] for r in rows}
        if not days:
            raise ValueError("Missing configured source coverage: " + pid)
        first, last = min(days), max(days)
        expected = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
        if len(rows) != len(days) * len(METRICS):
            raise ValueError("Incomplete daily metric coverage")
        coverage[pid] = dict(
            first_date=first,
            last_date=last,
            observed_days=len(days),
            missing_days=expected - len(days),
            missing_values=sum(r["value"] == "" for r in rows),
            age_days=(date.fromisoformat(at[:10]) - date.fromisoformat(last)).days,
        )
    return coverage
