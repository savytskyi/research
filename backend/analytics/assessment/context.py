"""Bounded context from existing infrastructure, official Gulf and PortWatch dashboard snapshots."""

import csv
import hashlib
import json
from datetime import date
from backend.analytics.assessment.calculations import finite
from backend.analytics.assessment.storage import shared
from backend.storage.path_io import data_exists, read_data_bytes


def freeze(root, key, value, hashes, objects):
    """Freeze an immutable input. Identity is the SHA-256 of its canonical JSON bytes; the
    bytes are stored as deduplicated, compressed chunks (assessment/storage.py)."""
    return frozen_ref(key, store(root).put_value(value), hashes, objects)


def frozen_ref(key, sha, hashes, objects):
    """Record an input already present in the compact store under ``sha``."""
    hashes[key] = sha
    objects[key] = dict(directory="assessment", file=f"objects/{sha}.json", sha256=sha)
    return key


def store(root):
    """The assessment store shared by this run (research.duckdb; committed by the publication)."""
    return shared(root)


# PortWatch sees AIS-visible vessels only. Gulf, Hormuz and Yanbu tankers are suspected to run largely AIS-dark since the
# 2026 Hormuz disruption (HORMUZ_SUPPLY_DISRUPTION.md §9), so these groups' low activity is unconfirmed, not lost supply.
AIS_UNDERCOVERAGE_ISO3 = {"SAU", "IRQ", "KWT", "ARE", "IRN", "QAT", "OMN", "BHR"}
AIS_UNDERCOVERAGE_GROUPS = {
    "region:persian_gulf",
    "region:red_sea",
    "region:gulf_of_oman",
    "custom:hormuz_dependent_exporters",
}
AIS_UNDERCOVERAGE_NOTE = (
    " AIS undercoverage suspected (AIS-dark tankers in the Gulf, Hormuz and Yanbu): low visible activity is "
    "unconfirmed and must not be read as lost supply or a confirmed physical disruption."
)


def ais_undercoverage(group_id):
    kind, _, key = str(group_id).partition(":")
    return group_id in AIS_UNDERCOVERAGE_GROUPS or (
        kind in ("country", "country_export") and key in AIS_UNDERCOVERAGE_ISO3
    )


def infrastructure_context(root, as_of, hashes, objects):
    """Committed infrastructure inferences: disruption context, never barrels lost."""
    path = root / "data/derived/infrastructure_status_daily.csv"
    if not data_exists(path):
        return [
            dict(
                source="Shipping disruptions",
                freshness="missing",
                note="No committed infrastructure evidence",
                chart="/physical",
            )
        ]
    content = read_data_bytes(path)
    rows = list(csv.DictReader(content.decode().splitlines()))
    freeze(
        root,
        "shipping/infrastructure",
        dict(
            csv_sha256=hashlib.sha256(content).hexdigest(),
            csv=content.decode(),
            rows=rows,
        ),
        hashes,
        objects,
    )
    latest = {}
    for r in rows:
        current = latest.get(r["asset_id"])
        if r["date"] <= as_of.isoformat() and (
            current is None or r["as_of_at"] > current["as_of_at"]
        ):
            latest[r["asset_id"]] = r
    context = []
    for r in latest.values():
        observed = r.get("latest_observation_at")
        age = (as_of - date.fromisoformat(observed[:10])).days if observed else None
        key = freeze(
            root, "context/infrastructure/" + r["asset_id"], r, hashes, objects
        )
        context.append(
            dict(
                source="Shipping disruption: " + r["asset"],
                input_key=key,
                freshness="missing"
                if age is None
                else "future"
                if age < 0
                else "stale"
                if age > 14
                else "partial"
                if r["freshness"] != "fresh"
                else "fresh",
                age_days=age,
                state=r["inferred_status"],
                confidence=r["confidence"],
                note="Context only: " + r["confidence_reason"],
                supporting=r["supporting_evidence"],
                contradictory=r["conflicting_evidence"],
                revision_id=r["revision_id"],
                chart="/physical",
            )
        )
    return context


def additional_context(root, as_of, hashes, objects):
    context = []
    try:
        gulf = json.loads((root / "data/clean/gulf/disruptions.json").read_text())
        if gulf.get("schema_version") != 1:
            raise ValueError("Unsupported Gulf schema")
        reports = [
            r
            for r in gulf["reports"]
            if r.get("report_date") and date.fromisoformat(r["report_date"]) <= as_of
        ]
        report = max(reports, key=lambda r: r["report_date"], default=None)
        age = (
            (as_of - date.fromisoformat(report["report_date"])).days if report else None
        )
        recent = age is not None and age <= 2
        # Preserve the collector's gates; failed polling never certifies a current estimate.
        gates = (
            gulf.get("current_estimate_eligible")
            and gulf.get("current_estimated_oil_bpd") is not None
        )
        current = (
            report.get("oil_bpd")
            if report and recent and gates and not report.get("final_report")
            else None
        )
        if not finite(current):
            current = None
        key = freeze(root, "context/gulf", gulf, hashes, objects)
        context.append(
            dict(
                source="Official Gulf offshore shut-in",
                dimension="supply",
                freshness="missing"
                if report is None
                else "stale"
                if not recent
                else "partial"
                if current is None
                else "fresh",
                period=report.get("report_date") if report else None,
                age_days=age,
                current=current,
                unit="b/d reportedly shut in",
                input_key=key,
                observations=report,
                chart="/energy/supply",
                note="Official reported estimate of regional supply shut-in; context only. This is not measured global supply loss and is not added to EIA production changes.",
            )
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        context.append(
            dict(
                source="Official Gulf offshore shut-in",
                dimension="supply",
                freshness="missing",
                note=str(exc),
                chart="/energy/supply",
            )
        )
    try:
        directory = root / "data/clean/portwatch_global"
        manifest = json.loads((directory / "current.json").read_text())
        ref = manifest["files"]["snapshot"]
        path = (root / ref["path"]).resolve()
        if path.parent != (directory / "objects").resolve() or path.suffix != ".json":
            raise ValueError("Invalid PortWatch snapshot path")
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != ref["sha256"]:
            raise ValueError("PortWatch snapshot checksum mismatch")
        snapshot = json.loads(content)
        groups = snapshot[
            "groups"
        ]  # Every prepared shipping geography and role, without summing overlapping groups.
        if not groups:
            raise ValueError("Named PortWatch groups unavailable")
        key = freeze(
            root,
            "context/portwatch",
            dict(
                manifest_dates=manifest["dataset_dates"],
                groups=groups,
                upstream_sha256=ref["sha256"],
                methodology="Prepared tanker activity estimates; not petroleum barrels.",
            ),
            hashes,
            objects,
        )
        for group in sorted(groups, key=lambda r: r["group_id"]):
            period = group.get("last_complete_date")
            age = (as_of - date.fromisoformat(period)).days if period else None
            members = len(group.get("members", []))
            fraction = (
                len(group.get("members_with_data", [])) / members if members else 0
            )
            status = (
                "missing"
                if age is None
                else "future"
                if age < 0
                else "stale"
                if age > manifest["config"]["freshness_days"]
                else "partial"
                if fraction < 1
                else "fresh"
            )
            item = dict(
                source="PortWatch: " + group["name"],
                dimension="physical",
                freshness=status,
                period=period,
                age_days=age,
                coverage=fraction,
                input_key=key,
                observations=group.get("latest", {}),
                chart="/energy/shipping",
                note=f"Prepared tanker activity context; {fraction:.0%} of configured members have data. Seven-day averages and year-on-year changes remain source-defined estimates, not oil volumes or proof of disruption.",
            )
            if ais_undercoverage(group["group_id"]):
                item.update(
                    confidence="low",
                    ais_coverage="undercoverage_suspected",
                    note=item["note"] + AIS_UNDERCOVERAGE_NOTE,
                )
            context.append(item)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        context.append(
            dict(
                source="PortWatch shipping groups",
                dimension="physical",
                freshness="missing",
                note=str(exc),
                chart="/energy/shipping",
            )
        )
    return context
