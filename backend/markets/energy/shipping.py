"""PortWatch shipping observations gated on a recorded usage decision.

Collection is allowed only when config/portwatch_usage.json records an accepted
usage basis. No network access or fabricated empty history is provided otherwise.
See docs/data-sources.md for collection and local processing permissions.
"""

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from backend.common.paths import ROOT
from backend.collectors.monitoring.portwatch_policy import (
    ACCESS_REASON as ACCESS_REASON,
    ProviderStatus,
    ShippingAccessUnavailable as ShippingAccessUnavailable,
    portwatch_status,
    portwatch_usage as portwatch_usage,
    require_portwatch_access,
)


@dataclass(frozen=True)
class ShippingObservation:
    """Counts and modelled tonnes remain separate, with explicit provenance.

    None denotes missing data; zero is an observed zero. Tanker is a vessel
    classification, never a claim about crude oil or product cargo.
    """

    location_id: str
    location_name: str
    location_kind: Literal["port", "chokepoint", "region"]
    observation_date: date
    metric: Literal[
        "port_calls",
        "transit_calls",
        "estimated_imports",
        "estimated_exports",
        "estimated_transit_volume",
        "daily_tanker_count",
        "port_visits",
        "loitering_events",
        "ais_gaps",
        "encounters",
    ]
    vessel_category: Literal[
        "total", "cargo", "tanker", "container", "dry_bulk", "general_cargo", "roro"
    ]
    value: float | None
    unit: Literal["calls", "metric_tons", "events", "observed vessel identities"]
    source_url: str
    retrieved_at: datetime
    dataset: str = ""
    geography_sha256: str = ""
    methodology_id: str = ""


class PortWatchProvider:
    """IMF PortWatch, gated on the recorded usage decision; history reads committed generations."""

    def __init__(self, root=None):
        self.root = Path(root) if root is not None else ROOT

    def status(self) -> ProviderStatus:
        return portwatch_status(self.root)

    def require_access(self) -> None:
        require_portwatch_access(self.root)

    def history(
        self, location_ids: tuple[str, ...], start: date, end: date
    ) -> tuple[ShippingObservation, ...]:
        """Current (latest-revision) ports and chokepoints from the committed global generation."""
        require_portwatch_access(self.root, history=True)
        if start > end:
            raise ValueError("Shipping history start must precede end")
        from backend.collectors.monitoring.portwatch_global import (
            load_current,
            PORT_FIELDS,
            CHOKEPOINT_FIELDS,
        )

        manifest, tables = load_current(
            self.root, ("ports_daily", "chokepoints_daily"), set(location_ids)
        )
        if not manifest:
            raise ShippingAccessUnavailable(
                "PortWatch global history has not been collected"
            )
        out = []
        for kind, table, fields in (
            ("port", "ports_daily", PORT_FIELDS),
            ("chokepoint", "chokepoints_daily", CHOKEPOINT_FIELDS),
        ):
            frame = tables[table]
            frame = frame[
                frame["entity_id"].isin(location_ids)
                & (frame["date"] >= start.isoformat())
                & (frame["date"] <= end.isoformat())
            ]
            for row in frame.to_dict("records"):
                for field, (metric, category, unit) in fields.items():
                    value = row[field]
                    out.append(
                        ShippingObservation(
                            row["entity_id"],
                            row["entity_name"],
                            kind,
                            date.fromisoformat(row["date"]),
                            metric,
                            category,
                            None if value != value else float(value),
                            unit,
                            row["source_url"],
                            datetime.fromisoformat(row["retrieved_at"]),
                            table,
                            "",
                            "IMF_PortWatch_Tracking_Trade_From_Space",
                        )
                    )
        if set(location_ids) - {o.location_id for o in out}:
            raise ValueError("Unknown or uncollected PortWatch location")
        return tuple(out)


class GFWShippingProvider:
    """Read experimental, noncommercial history from verified local generations."""

    def __init__(self, root):
        self.root = Path(root)

    def status(self) -> ProviderStatus:
        from backend.collectors.monitoring.gfw_shipping import load

        try:
            manifest, tables = load(self.root, set())
            available = bool(manifest and tables["coverage"])
            state = "available" if available else "unavailable"
            reason = (
                "Experimental noncommercial GFW history; AIS/type coverage incomplete."
                if available
                else "No completed regional GFW history collected yet."
            )
        except (ValueError, OSError) as exc:
            state, reason = "unavailable", str(exc)
        return ProviderStatus(
            "Global Fishing Watch",
            state,
            reason,
            "https://api-doc.globalfishingwatch.org/our-apis/documentation/docs/license-rate-limits",
            date(2026, 10, 8),
        )

    def history(
        self, location_ids: tuple[str, ...], start: date, end: date
    ) -> tuple[ShippingObservation, ...]:
        from backend.collectors.monitoring.gfw_shipping import load, validate
        from backend.collectors.monitoring.official_store import digest

        if start > end:
            raise ValueError("Shipping history start must precede end")
        manifest, tables = load(self.root, set(location_ids))
        if not manifest or not tables["coverage"]:
            raise ShippingAccessUnavailable(
                "GFW regional history has not been collected"
            )
        if tables.loaded_regions is not None:
            # Validate every retained revision and raw receipt for requested
            # regions without materializing unrelated histories.
            selected = dict(
                tables,
                coverage=[
                    q for q in tables["coverage"] if q["region_id"] in location_ids
                ],
            )
            own = {r["revision_id"] for r in tables["revisions"]}
            withdrawals = {
                digest(w)
                for w in manifest.get("withdrawals", [])
                if w["revision_id"] in own
            }
            validate(self.root, manifest, selected, withdrawal_hashes=withdrawals)
        else:
            validate(self.root, manifest, tables)
        regions = {r["id"]: r for r in manifest["regions"]}
        if set(location_ids) - set(regions):
            raise ValueError("Unknown GFW shipping region")
        return tuple(
            ShippingObservation(
                row["region_id"],
                regions[row["region_id"]]["name"],
                "region",
                date.fromisoformat(row["date"]),
                row["metric"],
                "tanker",
                float(row["value"]) if row["value"] is not None else None,
                row["unit"],
                "https://globalfishingwatch.org/our-apis/",
                datetime.fromisoformat(row["retrieved_at"]),
                row["dataset"],
                row["region_sha256"],
                row["methodology_id"],
            )
            for row in tables["daily"]
            if row["region_id"] in location_ids
            and start.isoformat() <= row["date"] <= end.isoformat()
        )


if __name__ == "__main__":
    from backend.collectors.monitoring.collect_gfw_shipping import main

    raise SystemExit(main())
