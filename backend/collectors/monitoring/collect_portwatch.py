import argparse
import sys
from backend.collectors.monitoring.portwatch import sync, sync_from_global
from backend.common.common import ROOT, load_json
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text
from backend.collectors.monitoring.provider_state import (
    ProviderResult,
    portwatch_access,
    report_noncollection,
)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Saudi IMF PortWatch daily activity. By default derived from the "
        "committed portwatch_global generation (no requests); see docs/data-sources.md"
    )
    parser.add_argument(
        "--direct-api",
        action="store_true",
        help="Fallback: fetch the four Saudi ports from the PortWatch API instead of the global collector",
    )
    parser.add_argument(
        "--full-backfill",
        action="store_true",
        help="With --direct-api: explicitly reconcile all available history",
    )
    args = parser.parse_args(argv)
    if args.full_backfill and not args.direct_api:
        parser.error("--full-backfill requires --direct-api")
    try:
        access = portwatch_access(ROOT, "portwatch", history=not args.direct_api)
        if access is not None:
            print(f"{access.state}: {access.reason}")
            return access.exit_code
        config = load_json(ROOT / "config/portwatch.json")
        manifest = (
            sync(ROOT, config, full=args.full_backfill)
            if args.direct_api
            else sync_from_global(ROOT, config)
        )
        if isinstance(manifest, ProviderResult):
            print(f"{manifest.state}: {manifest.reason}")
            return manifest.exit_code
        # Publication already succeeded; telemetry failure must not relabel it as failed.
        try:
            append_run_log(
                "portwatch", "port_activity_daily", "ok", note=str(manifest["coverage"])
            )
        except Exception as log_error:
            print(
                "PortWatch committed; run log unavailable: "
                + redact_sensitive_text(log_error),
                file=sys.stderr,
            )
    except Exception as exc:
        detail = redact_sensitive_text(exc)
        report_noncollection(ROOT, "portwatch", ProviderResult("failed", detail))
        try:
            append_run_log("portwatch", "port_activity_daily", "failed", note=detail)
        except Exception:
            pass  # Report the collection error even when logging is unavailable.
        print(detail, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
