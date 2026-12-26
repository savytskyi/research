"""Current regional records selected from retained GFW shipping revisions."""

from backend.collectors.monitoring.official_store import digest

LEGACY_METHOD = "gfw_shipping_v1"


def active_rows(manifest, revisions):
    hashes = {digest(r) for r in manifest["regions"]}
    withdrawn = {w["revision_id"] for w in manifest.get("withdrawals", [])}
    return [
        r
        for r in {
            (r["record_id"], r["dataset"], r["methodology_id"]): r for r in revisions
        }.values()
        if r["revision_id"] not in withdrawn
        and r["region_sha256"] in hashes
        and r["product"] in manifest["config"]["products"]
    ]
