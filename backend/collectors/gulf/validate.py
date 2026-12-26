"""Validate preserved evidence and report-derived metrics without network access."""

import json
from hashlib import sha256
from datetime import datetime
from backend.common.common import ROOT
from backend.collectors.gulf.core import validate_report, analyze, parse_report


def validate(root=ROOT):
    data = json.loads((root / "data/clean/gulf/disruptions.json").read_text())
    if data.get("schema_version") != 1:
        raise ValueError("Invalid Gulf schema")
    keys = set()
    for r in data["report_history"]:
        validate_report(r)
        key = (r["source_url"], r["raw_sha256"])
        if key in keys:
            raise ValueError("Duplicate report revision")
        keys.add(key)
        raw = root / f"data/raw/gulf/{r['raw_sha256']}.bin"
        if sha256(raw.read_bytes()).hexdigest() != r["raw_sha256"]:
            raise ValueError("Raw BSEE checksum mismatch")
    for advisory in data.get("advisory_history", []):
        digests = [advisory["raw_sha256"]] + [
            advisory[k]["sha256"]
            for k in ("forecast_evidence", "public_advisory_evidence")
            if advisory.get(k)
        ]
        for digest in digests:
            raw = root / f"data/raw/gulf/{digest}.bin"
            if sha256(raw.read_bytes()).hexdigest() != digest:
                raise ValueError("Raw NOAA checksum mismatch")
    urls = set()
    for r in data["reports"]:
        if (
            r["source_url"] in urls
            or r.get("quality_status") == "quarantined_reused_url"
        ):
            raise ValueError("Duplicate or quarantined current report")
        urls.add(r["source_url"])
        original = parse_report(
            (root / f"data/raw/gulf/{r['raw_sha256']}.bin").read_text(), r
        )
        for field in (
            "oil_bpd",
            "gas_mmcf_d",
            "oil_pct",
            "gas_pct",
            "platforms_evacuated",
            "platforms_pct",
            "report_date",
            "survey_at",
            "final_report",
        ):
            if r.get(field) != original.get(field):
                raise ValueError(
                    f"Parsed BSEE {field} does not match original evidence"
                )
        if (r["source_url"], r["raw_sha256"]) not in keys:
            raise ValueError("Latest report missing preserved revision")
    derived = analyze(
        data["reports"],
        datetime.fromisoformat(data.get("analysis_at", data["fetched_at"])).date(),
        bsee_ok=data.get(
            "current_estimate_eligible", data["current_estimated_oil_bpd"] is not None
        ),
        as_of=data.get("analysis_at", data["fetched_at"]),
    )
    for field in (
        "events",
        "latest_report",
        "current_estimated_oil_bpd",
        "current_status",
        "production_freshness",
    ):
        if derived[field] != data[field]:
            raise ValueError(f"Derived {field} mismatch")
    print(f"Validated {len(keys)} revisions; {len(data['events'])} events")


if __name__ == "__main__":
    validate()
