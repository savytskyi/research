# FROZEN in scheduled syncs (orchestration/tiers.py FROZEN): failing its withdrawn-record
# guard since 2026-10-07. Runs directly or with --include-frozen; review the withdrawal before unfreezing.
import argparse
import sys
from backend.collectors.monitoring.gfw import sync, token_from_env
from backend.common.common import ROOT, load_json
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text
from backend.collectors.monitoring.provider_state import ProviderResult

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Delayed GFW vessel activity")
    parser.add_argument(
        "--full-backfill",
        action="store_true",
        help="Reconcile all locally tracked history",
    )
    args = parser.parse_args()
    token = token_from_env(ROOT)
    try:
        config = load_json(ROOT / "config/gfw.json")
        # Missing credentials should skip collection before optional geometry is read.
        zones = load_json(ROOT / config["zones_file"])["zones"] if token else []
        result = sync(ROOT, config, zones, token=token, full=args.full_backfill)
        try:
            append_run_log(
                "gfw",
                "vessel_activity",
                "ok" if result else "skipped",
                note="Delayed GFW" if result else "GFW_API_TOKEN absent",
            )
        except Exception as log_error:
            print(
                "GFW run log unavailable: " + redact_sensitive_text(log_error, [token]),
                file=sys.stderr,
            )
        if result is None:
            raise SystemExit(
                ProviderResult("permission_required", "GFW_API_TOKEN absent").exit_code
            )
    except Exception as exc:
        detail = redact_sensitive_text(exc, [token])
        append_run_log("gfw", "vessel_activity", "failed", note=detail)
        print(detail, file=sys.stderr)
        raise SystemExit(1)
