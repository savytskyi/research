"""Small region shards and interval coverage derived from committed source evidence."""

from datetime import date, timedelta
from heapq import nlargest
from collections import defaultdict
from backend.collectors.monitoring.official_store import digest
from backend.collectors.monitoring.gfw_identity import timestamp
from backend.collectors.monitoring.gfw_shipping_ledger import LEGACY_METHOD, active_rows
from backend.storage.path_io import data_digest, read_data_bytes
from backend.common.common import atomic_write_json

VISIBLE = (
    "record_id",
    "revision_id",
    "source_record_id",
    "canonical_event_id",
    "region_id",
    "region_name",
    "region_sha256",
    "product",
    "event_type",
    "timestamp",
    "end_timestamp",
    "latitude",
    "longitude",
    "vessel_type",
    "vessels",
    "confidence",
    "port_id",
    "port_name",
    "port_country",
    "country",
    "dataset",
    "source_url",
    "retrieved_at",
    "location_method",
    "methodology_id",
)


def intervals(queries, start, end):
    spans = sorted(
        (max(start, q["start"]), min(end, q["end"]))
        for q in queries
        if q["end"] > start and q["start"] < end
    )
    merged = []
    for first, last in spans:
        if first >= last:
            continue
        if merged and first <= merged[-1][1]:
            merged[-1][1] = max(last, merged[-1][1])
        else:
            merged.append([first, last])
    missing, cursor = [], start
    for first, last in merged:
        if cursor < first:
            missing.append({"start": cursor, "end": first})
        cursor = last
    if cursor < end:
        missing.append({"start": cursor, "end": end})
    days = sum((date.fromisoformat(b) - date.fromisoformat(a)).days for a, b in merged)
    return merged, missing, days


def current_observations(manifest, tables):
    """One shared composite-history policy for summaries and frontend observations."""

    owners = {
        (p["region_sha256"], p["product"], p["date"]): (
            p["dataset"],
            p["methodology_id"],
        )
        for p in tables["daily"]
    }
    latest = {
        (q["region_sha256"], q["product"]): (
            q["dataset"],
            q.get("methodology_id", LEGACY_METHOD),
        )
        for q in tables["coverage"]
    }
    return [
        r
        for r in active_rows(manifest, tables["revisions"])
        if owners.get(
            (r["region_sha256"], r["product"], r["observation_date"]),
            latest.get((r["region_sha256"], r["product"])),
        )
        == (r["dataset"], r["methodology_id"])
    ]


def coverage_summary(manifest, tables, current=None):

    if current is None:
        current = current_observations(manifest, tables)
    out = []
    for region in {r["id"]: r for r in manifest["regions"]}.values():
        if (
            getattr(tables, "loaded_regions", None) is not None
            and region["id"] not in tables.loaded_regions
        ):
            continue
        rh = digest(region)
        observed = [r for r in current if r["region_sha256"] == rh]
        products = []
        for product, settings in manifest["config"]["products"].items():
            target = max(
                manifest["config"]["history_start"],
                settings.get("available_start") or manifest["config"]["history_start"],
            )
            end = (
                (
                    timestamp(manifest["computed_at"])
                    - timedelta(hours=settings["delay_hours"])
                )
                .date()
                .isoformat()
            )
            queries = [
                q
                for q in tables["coverage"]
                if q["region_sha256"] == rh and q["product"] == product
            ]
            merged, missing, days = (
                intervals(queries, target, end) if target < end else ([], [], 0)
            )
            total = max(0, (date.fromisoformat(end) - date.fromisoformat(target)).days)
            scope = next(
                (
                    s
                    for s in reversed(list(manifest["scopes"].values()))
                    if s["region_sha256"] == rh and s["product"] == product
                ),
                {},
            )
            state = scope.get("status")
            verified = settings.get("availability_status") == "documented"
            status = (
                state
                if state in ("failed", "unavailable")
                else "complete"
                if not missing and total and verified
                else "partial"
                if queries
                else "unavailable"
            )
            rows = [r for r in observed if r["product"] == product]
            products.append(
                {
                    "product": product,
                    "status": status,
                    "target_start": target,
                    "target_end": end,
                    "availability": {
                        k: settings.get(k)
                        for k in (
                            "available_start",
                            "availability_status",
                            "availability_source",
                            "availability_note",
                        )
                    },
                    "covered_days": days,
                    "target_days": total,
                    "progress_percent": round(100 * days / total, 3) if total else None,
                    "target_complete": bool(total and not missing),
                    "complete_intervals": merged,
                    "missing_periods": missing,
                    "earliest_observation": min(
                        (r["observation_date"] for r in rows), default=None
                    ),
                    "latest_observation": max(
                        (r["observation_date"] for r in rows), default=None
                    ),
                    "last_success_at": max(
                        (q["retrieved_at"] for q in queries), default=None
                    ),
                    "detail": scope.get("detail", ""),
                }
            )
        # Count identities once per region. These are observed identities, not a physical fleet census.
        identities = {}
        for row in sorted(
            observed, key=lambda r: (r["observation_date"], r["retrieved_at"])
        ):
            for vessel in row["vessels"]:
                identities[vessel["id"]] = vessel
        unknown = sum(v["vessel_type"] == "unknown" for v in identities.values())
        latest = max((r["observation_date"] for r in observed), default=None)
        age = (
            (
                timestamp(manifest["computed_at"]).date() - date.fromisoformat(latest)
            ).days
            if latest
            else None
        )
        source_delay = (
            max(
                (s["delay_hours"] for s in manifest["config"]["products"].values()),
                default=96,
            )
            / 24
        )
        out.append(
            {
                "region_id": region["id"],
                "products": products,
                "earliest_observation": min(
                    (r["observation_date"] for r in observed), default=None
                ),
                "latest_observation": latest,
                "last_success_at": max(
                    (p["last_success_at"] for p in products if p["last_success_at"]),
                    default=None,
                ),
                "observed_vessel_count": len(identities) if observed else None,
                "known_tanker_count": sum(
                    v["vessel_type"] == "tanker" for v in identities.values()
                )
                if observed
                else None,
                "unknown_vessel_count": unknown if observed else None,
                "classification_fraction": (len(identities) - unknown) / len(identities)
                if identities
                else None,
                "observation_age_days": age,
                "source_latency_days": age,
                "freshness": "unknown"
                if age is None
                else "stale"
                if age > source_delay + 3
                else "current",
                "freshness_threshold_days": source_delay + 3,
                "limitations": "Observed AIS identities; unknown types may include commercial vessels. Counts do not establish transit or cargo. Source latency is observed age, not a provider SLA. Historical completeness is query coverage, not AIS reception.",
            }
        )
    return out


def regional_payload(manifest, tables, region, summary, rows=None):
    if rows is None:
        rows = [
            r
            for r in current_observations(manifest, tables)
            if r["region_id"] == region
        ]
    # Only the latest 250 are shown; do not sort the entire regional archive.
    visible = nlargest(250, rows, key=lambda r: (r["timestamp"], r["revision_id"]))
    points = [
        {
            k: v
            for k, v in p.items()
            if k not in ("evidence_revision_ids", "quality_notes")
        }
        for p in tables["daily"]
        if p["region_id"] == region
    ]
    return {
        "points": points,
        "observations": [{k: r.get(k) for k in VISIBLE} for r in visible],
        "observation_count": len(rows),
        "coverage": summary,
    }


def prepare(root, folder, manifest, tables):
    selected = getattr(tables, "loaded_regions", None)
    entries = {
        region: entry
        for region, entry in manifest.get("frontend", {}).items()
        if selected is not None and region not in selected
    }
    # Advance coverage and age metadata for untouched regions from small shards,
    # preserving the unchanged observation/classification statistics. Never load
    # their source ledgers just to advance the presentation clock.
    if selected is not None:
        import json
        from backend.collectors.monitoring.gfw_shipping_partitions import Tables

        lightweight = Tables(revisions=[], daily=[], coverage=tables["coverage"])
        for summary in coverage_summary(manifest, lightweight, current=[]):
            region = summary["region_id"]
            if region in selected or region not in entries:
                continue
            previous = entries[region]
            path = (root / previous["path"]).resolve()
            if not path.is_relative_to(
                (root / "data/clean/gfw_shipping/versions").resolve()
            ):
                raise ValueError("Invalid shipping frontend path")
            content = read_data_bytes(path)
            if digest(content) != previous["sha256"]:
                raise ValueError("Shipping frontend checksum mismatch")
            value = json.loads(content)
            old = value["coverage"]
            for key in (
                "earliest_observation",
                "latest_observation",
                "observed_vessel_count",
                "known_tanker_count",
                "unknown_vessel_count",
                "classification_fraction",
            ):
                summary[key] = old[key]
            old_products = {p["product"]: p for p in old["products"]}
            for product in summary["products"]:
                prior = old_products.get(product["product"], {})
                for key in ("earliest_observation", "latest_observation"):
                    product[key] = prior.get(key)
            latest = summary["latest_observation"]
            age = (
                (
                    timestamp(manifest["computed_at"]).date()
                    - date.fromisoformat(latest)
                ).days
                if latest
                else None
            )
            summary["observation_age_days"] = summary["source_latency_days"] = age
            summary["freshness"] = (
                "unknown"
                if age is None
                else "stale"
                if age > summary["freshness_threshold_days"]
                else "current"
            )
            value["coverage"] = summary
            semantic = digest(value)
            if previous.get("content_sha256") != semantic:
                new_path = folder / (region + ".frontend.json")
                atomic_write_json(value, new_path)
                entries[region] = {
                    "path": str(new_path.relative_to(root)),
                    "sha256": data_digest(new_path),
                    "content_sha256": semantic,
                }
    current = current_observations(manifest, tables)
    regional = defaultdict(list)
    for row in current:
        regional[row["region_id"]].append(row)
    for summary in coverage_summary(manifest, tables, current=current):
        region = summary["region_id"]
        path = folder / (region + ".frontend.json")
        value = regional_payload(
            manifest, tables, region, summary, rows=regional[region]
        )
        semantic = digest(value)
        previous = manifest.get("frontend", {}).get(region, {})
        if previous.get("content_sha256") == semantic:
            entries[region] = previous
            continue
        atomic_write_json(value, path)
        entries[region] = {
            "path": str(path.relative_to(root)),
            "sha256": data_digest(path),
            "content_sha256": semantic,
        }
    return entries


def validate_prepared(root, manifest, tables):
    import json

    if "frontend" not in manifest:
        return  # Archived generations predate prepared shards.
    summaries = coverage_summary(manifest, tables)
    if set(manifest["frontend"]) != {r["region_id"] for r in summaries}:
        raise ValueError("Incomplete shipping frontend shards")
    for summary in summaries:
        entry = manifest["frontend"][summary["region_id"]]
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to(
            (root / "data/clean/gfw_shipping/versions").resolve()
        ):
            raise ValueError("Invalid shipping frontend path")
        content = read_data_bytes(path)
        if digest(content) != entry["sha256"] or json.loads(
            content
        ) != regional_payload(manifest, tables, summary["region_id"], summary):
            raise ValueError("Shipping frontend shard differs from normalized history")
