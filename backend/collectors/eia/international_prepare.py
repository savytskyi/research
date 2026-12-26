"""Refresh comparisons after JODI, domestic EIA and OPEC collection."""

from backend.common.common import ROOT
from backend.collectors.eia.international_build import build

if __name__ == "__main__":
    result = build(ROOT)
    if (
        any(item["status"] == "error" for item in result["comparison_health"].values())
        or result.get("retention_health", {}).get("status") == "error"
    ):
        raise SystemExit(1)
