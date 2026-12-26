"""Bounded, resumable noncommercial shipping collection; legacy GFW is separate."""

import argparse
import sys

from backend.collectors.monitoring.gfw import token_from_env
from backend.collectors.monitoring.gfw_shipping import sync
from backend.common.common import ROOT, load_json
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text
from backend.collectors.monitoring.provider_state import ProviderResult
from backend.collectors.monitoring.official_store import read_json


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Experimental noncommercial GFW tanker activity"
    )
    parser.add_argument(
        "command", nargs="?", choices=("sync", "reconcile"), default="sync"
    )
    parser.add_argument(
        "--start", help="Historical target YYYY-MM-DD (earliest 2012-01-01)"
    )
    parser.add_argument("--end", help="Inclusive reconciliation end YYYY-MM-DD")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and compare without publishing data or advancing checkpoints",
    )
    parser.add_argument(
        "--region", action="append", help="Collect only this region ID; repeatable"
    )
    parser.add_argument(
        "--product", action="append", help="Collect only this product; repeatable"
    )
    parser.add_argument(
        "--max-chunks",
        type=int,
        help="Maximum complete region/product windows this run",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        help="Maximum HTTP attempts including identities/retries",
    )
    parser.add_argument("--chunk-days", type=int, help="Days per historical window")
    parser.add_argument(
        "--max-identity-batches",
        type=int,
        help="Bounded identity batches per run (zero disables enrichment)",
    )
    args = parser.parse_args(argv)
    if args.command == "reconcile" and (not args.start or not args.end):
        parser.error("reconcile requires --start and --end (inclusive)")
    if args.command != "reconcile" and (args.end or args.dry_run):
        parser.error("--end and --dry-run require reconcile")
    config = load_json(ROOT / "config/gfw_shipping.json")
    regions = load_json(ROOT / config["regions_file"])["regions"]
    if args.start and args.command != "reconcile":
        config["history_start"] = args.start
    for key in ("max_chunks", "max_requests", "chunk_days", "max_identity_batches"):
        if getattr(args, key) is not None:
            config[key] = getattr(args, key)
    if args.region:
        if set(args.region) - {r["id"] for r in regions}:
            parser.error("Unknown shipping region")
        regions = [r for r in regions if r["id"] in args.region]
    if args.product:
        if set(args.product) - set(config["products"]):
            parser.error("Unknown shipping product")
        config["products"] = {
            p: s for p, s in config["products"].items() if p in args.product
        }
    token = token_from_env(ROOT)
    try:
        result = sync(
            ROOT,
            config,
            regions,
            token=token,
            reconcile=(args.start, args.end) if args.command == "reconcile" else None,
            dry_run=args.dry_run,
        )
        if args.dry_run:
            return 0 if result else 1
        try:
            append_run_log(
                "gfw_shipping",
                "tanker_activity",
                read_json(ROOT / "state/gfw_shipping_health.json", {}).get(
                    "poll_status", "partial"
                )
                if result
                else "skipped",
                note="Bounded experimental collection"
                if result
                else "GFW_API_TOKEN absent",
            )
        except Exception as log_error:
            print(
                "GFW shipping run log unavailable: "
                + redact_sensitive_text(log_error, [token]),
                file=sys.stderr,
            )
        if result is None:
            return ProviderResult(
                "permission_required", "GFW_API_TOKEN absent"
            ).exit_code
    except Exception as exc:
        detail = redact_sensitive_text(exc, [token])
        append_run_log("gfw_shipping", "tanker_activity", "failed", note=detail)
        print(detail, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
