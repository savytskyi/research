"""Discover new Sentinel-1 evidence; optional bounded server-side previews."""

from pathlib import Path
import argparse
import sys
from backend.common.app_settings import load_environment
from backend.collectors.monitoring.copernicus import sync
from backend.common.common import ROOT, load_json
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text
import os

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full-backfill",
        action="store_true",
        help="Reconcile configured initial_days window",
    )
    parser.add_argument("--config", type=Path, default=ROOT / "config/copernicus.json")
    args = parser.parse_args()
    load_environment(ROOT)
    try:
        config = load_json(args.config)
        rois = load_json(ROOT / config["rois_file"])["rois"]
        snapshot = sync(ROOT, config, rois, full=args.full_backfill)
        count = len(snapshot["observations"])
        append_run_log(
            "copernicus",
            "satellite_observations",
            "ok",
            rows_after=count,
            note="STAC metadata; see state/copernicus_health.json for imagery status",
        )
        print(
            f"Copernicus: {count} evidence revisions; data/clean/copernicus/current.json"
        )
    except Exception as exc:
        detail = (
            "Copernicus collection failed: "
            + type(exc).__name__
            + ": "
            + redact_sensitive_text(
                exc,
                secrets=(os.getenv("CDSE_CLIENT_ID"), os.getenv("CDSE_CLIENT_SECRET")),
            )
        )
        append_run_log("copernicus", "satellite_observations", "failed", note=detail)
        print(detail, file=sys.stderr)
        raise SystemExit(1)
