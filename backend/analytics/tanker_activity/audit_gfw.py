"""Offline audit of existing GFW evidence; writes only the resulting report.

Uses the existing checksum validation, active revision selection and identities.
Run with the repository's Python dependencies installed.
"""

import json
from backend.common.paths import ROOT


def audit(root):
    from backend.collectors.monitoring.gfw_shipping import load
    from backend.collectors.monitoring.gfw_shipping_ledger import active_rows
    from backend.analytics.tanker_activity.core import (
        inside,
        load_config,
        stamp,
        utcnow,
    )
    from backend.analytics.tanker_activity.sync import atomic_json

    config = load_config(root)
    manifest, tables = load(root)
    now = utcnow()
    candidates = []
    for r in active_rows(manifest, tables["revisions"]) if manifest else []:
        if r["product"] != "port_visits" or stamp(r["retrieved_at"]) > stamp(now):
            continue
        lat, lon = r.get("latitude"), r.get("longitude")
        nearby = (
            lat is not None
            and lon is not None
            and 23.85 <= float(lat) <= 24.15
            and 38 <= float(lon) <= 38.4
        )
        if not nearby and "yanbu" not in (r.get("port_name") or "").lower():
            continue
        point = (
            (float(lon), float(lat)) if lat is not None and lon is not None else None
        )
        terminal = bool(
            point
            and inside(
                point, config["zone_snapshots"]["yanbu_crude_terminal"]["geometry"]
            )
        )
        anchorage = bool(
            point
            and inside(point, config["zone_snapshots"]["yanbu_anchorage"]["geometry"])
        )
        candidates.append(
            {
                k: r.get(k)
                for k in (
                    "revision_id",
                    "timestamp",
                    "end_timestamp",
                    "latitude",
                    "longitude",
                    "port_name",
                    "confidence",
                    "vessels",
                    "location_method",
                    "source_url",
                    "retrieved_at",
                )
            }
            | {
                "within_terminal_polygon": terminal,
                "within_anchorage_polygon": anchorage,
                "usable_as_confirmed_movement_reference": False,
                "exclusion_reason": "GFW event mean location is not a raw track or independent terminal-call confirmation.",
            }
        )
    result = {
        "as_of": now,
        "source_generation_at": manifest["computed_at"] if manifest else None,
        "source_revisions_sha256": manifest["files"]["revisions"]["sha256"]
        if manifest
        else None,
        "nearby_port_visit_candidates": len(candidates),
        "candidates": candidates,
        "raw_ais_fixes_reused": 0,
        "confirmed_reference_movements": 0,
        "note": "Broader Yanbu context only. Regional daily presence has no coordinates; GFW events are not position observations. Existing dated classifications remain attached without promoting broad Cargo/Other to tankers.",
    }
    atomic_json(root / "reports/tanker_activity_gfw_audit.json", result)
    return result


if __name__ == "__main__":
    print(json.dumps(audit(ROOT), indent=2))
